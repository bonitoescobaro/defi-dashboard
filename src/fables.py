"""Позиции в Fables: настоящие числа с цепи, без оценок по доходности пула.

Почему не «доходность пула × моя доля»: комиссии получает только та
ликвидность, что лежит в диапазоне, и у узкого диапазона своя доля. Считать
надо по позиции: (собранные комиссии + накопленные, но не собранные) / капитал
/ возраст. На живых данных 13.12.2026 это дало 9,4% годовых там, где оценка
через «долю от активного TVL × суточные комиссии пула» давала 379% — ошибка в
сорок раз.

Откуда что берётся:
- список диапазонов кошелька — индексатор самого сайта
  (POST /api/indexer, op=ranges): pool_id, range_id, вложенный капитал
  (netCapitalUsd), уже собранные комиссии (claimedFeesUsd), время открытия;
- живое состояние диапазона — контракт-линза Fables
  0xE44c0BAb43BdD47e7Ab40236bC183dCc77A9ED6c, метод
  userRanges(hook, owner, ids[]): в диапазоне ли позиция, сколько в ней токенов,
  сколько комиссий накоплено, доля активной ликвидности;
- метаданные токенов — tokenStates(tokens[]): десятичные знаки и тикеры.

Хук нужен отдельным аргументом, а из pool id он не выводится, поэтому лежит в
src/fables_pools.py — реестре, снятом с сайта.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone

from .fables_pools import hook_for, slug_for

LENS = "0xE44c0BAb43BdD47e7Ab40236bC183dCc77A9ED6c"
INDEXER_URL = "https://www.fables.fi/api/indexer"
RPC_URL = "https://rpc.mainnet.chain.robinhood.com"

# Селекторы посчитаны keccak256 от сигнатур (проверены на известных векторах):
#   userRanges(address,address,uint256[]) -> 0xfd3caad1
#   tokenStates(address[])                -> 0x7dd39885
SEL_USER_RANGES = "0xfd3caad1"
SEL_TOKEN_STATES = "0x7dd39885"

PAGE = 200  # индексатор отдаёт страницами

# Поля строки userRanges по порядку — порядок из ABI, менять нельзя.
RANGE_FIELDS = [
    ("rangeId", "uint"), ("keyVerified", "bool"),
    ("currency0", "addr"), ("currency1", "addr"), ("fee", "uint"),
    ("tickSpacing", "int24"), ("hooks", "addr"),
    ("tickLower", "int24"), ("tickUpper", "int24"),
    ("shares", "uint"), ("staked", "uint"),
    ("claimable0", "uint"), ("claimable1", "uint"),
    ("totalShares", "uint"), ("totalStaked", "uint"),
    ("claimFeeBps", "uint"), ("claimPaused", "bool"), ("settling", "bool"),
    ("sqrtPriceX96", "uint"), ("tick", "int24"), ("inRange", "bool"),
    ("ticksToLower", "int24"), ("ticksToUpper", "int24"),
    ("poolLiquidity", "uint"), ("shareOfActiveE18", "uint"),
    ("amount0", "uint"), ("amount1", "uint"),
]

TOKEN_FIELDS = [
    ("token", "addr"), ("isNative", "bool"), ("decimals", "uint"),
    ("decimalsAnswered", "bool"), ("totalSupply", "uint"),
    ("uiMultiplier", "uint"), ("hasUiMultiplier", "bool"), ("symbol", "string"),
]


# ------------------------------------------------------------------ утилиты
def _post_json(url: str, payload: dict, *, tries: int = 3, timeout: int = 45) -> dict:
    """POST с повторами: сеть на этом хосте нестабильна."""
    last: Exception | None = None
    for attempt in range(tries):
        try:
            request = urllib.request.Request(
                url,
                data=json.dumps(payload).encode(),
                headers={"content-type": "application/json", "accept": "application/json",
                         "User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                return json.load(resp)
        except Exception as exc:
            last = exc
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
    raise RuntimeError(f"{type(last).__name__}: {last}")


def _rpc(method: str, params: list, *, tries: int = 3, timeout: int = 45):
    result = _post_json(RPC_URL, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                        tries=tries, timeout=timeout)
    if "error" in result:
        raise RuntimeError(f"RPC вернул ошибку: {result['error']}")
    value = result.get("result")
    if value is None:
        raise RuntimeError("RPC вернул пустой ответ")
    return value


def _word(value: int) -> str:
    return f"{value & ((1 << 256) - 1):064x}"


def _addr_word(address: str) -> str:
    return str(address).lower().replace("0x", "").rjust(64, "0")


def _signed(value: int, bits: int) -> int:
    """int24 в ABI приходит расширенным до 32 байт — снимаем дополнение."""
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >= (1 << (bits - 1)) else value


def _hex_words(hexdata: str) -> list[int]:
    raw = bytes.fromhex(hexdata[2:] if hexdata.startswith("0x") else hexdata)
    return [int.from_bytes(raw[i:i + 32], "big") for i in range(0, len(raw) - 31, 32)]


def _as_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ запросы
def encode_user_ranges(hook: str, owner: str, ids: list[int]) -> str:
    data = SEL_USER_RANGES + _addr_word(hook) + _addr_word(owner) + _word(96) + _word(len(ids))
    return data + "".join(_word(i) for i in ids)


def encode_token_states(tokens: list[str]) -> str:
    data = SEL_TOKEN_STATES + _word(32) + _word(len(tokens))
    return data + "".join(_addr_word(t) for t in tokens)


def decode_user_ranges(hexdata: str) -> list[dict]:
    """Разбор ответа userRanges: массив статичных кортежей."""
    words = _hex_words(hexdata)
    base0 = words[0] // 32
    count = words[base0]
    width = len(RANGE_FIELDS)
    rows = []
    for n in range(count):
        base = base0 + 1 + n * width
        row: dict = {}
        for i, (name, kind) in enumerate(RANGE_FIELDS):
            value = words[base + i]
            if kind == "bool":
                row[name] = bool(value)
            elif kind == "int24":
                row[name] = _signed(value, 24)
            elif kind == "addr":
                row[name] = "0x" + f"{value:040x}"
            else:
                row[name] = value
        rows.append(row)
    return rows


def decode_token_states(hexdata: str) -> list[dict]:
    """Разбор ответа tokenStates: кортежи с динамической строкой внутри."""
    words = _hex_words(hexdata)
    raw = bytes.fromhex(hexdata[2:] if hexdata.startswith("0x") else hexdata)
    array_off = words[0] // 32
    count = words[array_off]
    out = []
    for n in range(count):
        tuple_off = array_off + 1 + words[array_off + 1 + n] // 32
        row: dict = {}
        for i, (name, kind) in enumerate(TOKEN_FIELDS):
            value = words[tuple_off + i]
            if kind == "bool":
                row[name] = bool(value)
            elif kind == "addr":
                row[name] = "0x" + f"{value:040x}"
            elif kind == "string":
                start = (tuple_off + value // 32) * 32
                length = int.from_bytes(raw[start:start + 32], "big")
                row[name] = raw[start + 32:start + 32 + length].decode("utf-8", "replace")
            else:
                row[name] = value
        out.append(row)
    return out


def fetch_ranges(address: str, *, tries: int = 3) -> list[dict]:
    """Все диапазоны кошелька из индексатора сайта (постранично)."""
    rows: list[dict] = []
    for offset in range(0, PAGE * 10, PAGE):
        payload = _post_json(INDEXER_URL,
                             {"op": "ranges", "address": address.lower(), "off": offset},
                             tries=tries)
        chunk = (payload.get("data") or {}).get("Position") or []
        rows.extend(chunk)
        if len(chunk) < PAGE:
            break
    return rows


def read_user_ranges(hook: str, owner: str, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    result = _rpc("eth_call", [{"to": LENS, "data": encode_user_ranges(hook, owner, ids)}, "latest"])
    return decode_user_ranges(result)


def read_token_states(tokens: list[str]) -> dict[str, dict]:
    if not tokens:
        return {}
    result = _rpc("eth_call", [{"to": LENS, "data": encode_token_states(tokens)}, "latest"])
    return {row["token"].lower(): row for row in decode_token_states(result)}


# ------------------------------------------------------------------ расчёт
def value_in_quote(row: dict, amount0: int, amount1: int, decimals1: int) -> float:
    """Стоимость в токене-котировке (USDG, то есть примерно в долларах).

    Цена из sqrtPriceX96 уже учитывает разницу десятичных знаков, поэтому
    делить на 10**decimals0 не нужно: множители сокращаются.
    """
    price = (row["sqrtPriceX96"] / 2 ** 96) ** 2
    return (amount0 * price + amount1) / (10 ** decimals1)


def build_position(meta: dict, row: dict, tokens: dict[str, dict], now: int) -> dict:
    """Одна позиция: капитал, комиссии, статус и доходность."""
    quote = tokens.get(str(row["currency1"]).lower(), {})
    decimals1 = int(quote.get("decimals") or 6)
    base = tokens.get(str(row["currency0"]).lower(), {})
    decimals0 = int(base.get("decimals") or 18)
    pair = "%s/%s" % (base.get("symbol") or "?", quote.get("symbol") or "?")

    capital = _as_float(meta.get("netCapitalUsd")) or 0.0
    claimed = _as_float(meta.get("claimedFeesUsd")) or 0.0
    unclaimed = value_in_quote(row, row["claimable0"], row["claimable1"], decimals1)
    opened = int(meta.get("openedAt") or now)
    days = max((now - opened) / 86400.0, 1e-9)
    fees = claimed + unclaimed
    # Цена котировки за единицу базового актива и абсолютные границы полосы:
    # нужны, чтобы проиграть эту же позицию по дневной истории пула.
    price = (row["sqrtPriceX96"] / 2 ** 96) ** 2 * 10 ** (decimals0 - decimals1)

    if row["shares"] == 0 and unclaimed <= 0:
        status = "закрыта"
    elif row["inRange"]:
        status = "в диапазоне"
    else:
        status = "вне диапазона"

    return {
        "pool_id": str(meta.get("pool_id", "")).lower(),
        "slug": slug_for(str(meta.get("pool_id", ""))) or "?",
        "pair": pair,
        "range_id": "0x%064x" % row["rangeId"],
        "status": status,
        "in_range": bool(row["inRange"]) and row["shares"] > 0,
        "days": days,
        "capital_usd": capital,
        "claimed_usd": claimed,
        "unclaimed_usd": unclaimed,
        "fees_usd": fees,
        "apr_pct": (fees / capital * 365 / days * 100) if capital > 0 else None,
        "amount0": row["amount0"] / (10 ** int(base.get("decimals") or 18)),
        "amount1": row["amount1"] / (10 ** decimals1),
        "base_symbol": base.get("symbol") or "?",
        "quote_symbol": quote.get("symbol") or "?",
        "decimals0": decimals0,
        "decimals1": decimals1,
        "price_quote": price,
        "tick": row["tick"],
        "tick_lower": row["tick"] - row["ticksToLower"],
        "tick_upper": row["tick"] + row["ticksToUpper"],
        "share_of_active_pct": row["shareOfActiveE18"] / 1e18 * 100,
        "ticks_to_lower": row["ticksToLower"],
        "ticks_to_upper": row["ticksToUpper"],
        "claim_fee_bps": row["claimFeeBps"],
    }


def summarize(positions: list[dict]) -> dict:
    """Итог по живым позициям; закрытые отдаём отдельным списком.

    Закрытые в итог не идут: капитал из них выведен, комиссии уже собраны, и
    смешивать их с текущей доходностью нельзя.
    """
    live = [p for p in positions if p["status"] != "закрыта"]
    closed = [p for p in positions if p["status"] == "закрыта"]
    capital = sum(p["capital_usd"] for p in live)
    fees = sum(p["fees_usd"] for p in live)
    weighted_capital_days = sum(p["capital_usd"] * p["days"] for p in live)
    apr = (fees / weighted_capital_days * 365 * 100) if weighted_capital_days > 0 else None
    return {
        "live": live,
        "closed": closed,
        "capital_usd": capital,
        "fees_usd": fees,
        "apr_pct": apr,
        "in_range_count": sum(1 for p in live if p["in_range"]),
    }


def portfolio(addresses: list[str]) -> dict:
    """Позиции в Fables по всем кошелькам.

    Сеть молчит → пустой список и причина в reason. Никаких выдуманных чисел.
    """
    now = int(time.time())
    positions: list[dict] = []
    reason = ""
    try:
        for address in addresses or []:
            metas = fetch_ranges(address)
            if not metas:
                continue
            by_hook: dict[str, list[dict]] = {}
            for meta in metas:
                hook = hook_for(str(meta.get("pool_id", "")))
                if hook:
                    by_hook.setdefault(hook, []).append(meta)
            for hook, group in by_hook.items():
                ids = [int(m["range_id"], 16) for m in group]
                rows = read_user_ranges(hook, address, ids)
                if not rows:
                    continue
                tokens = read_token_states([rows[0]["currency0"], rows[0]["currency1"]])
                for meta, row in zip(group, rows):
                    positions.append(build_position(meta, row, tokens, now))
            unresolved = [m for m in metas if not hook_for(str(m.get("pool_id", "")))]
            if unresolved:
                reason = "часть пулов не сопоставлена с реестром хуков"
        if not positions and not reason:
            reason = "позиций в Fables не найдено"
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:200]
    return {**summarize(positions), "reason": reason, "read_at": _now_iso()}
