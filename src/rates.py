"""Ставка займа и доходность фарма: числа приходят с сети.

Зачем модуль: раньше и ставка займа по USDC, и доходность пула фарма были
вписаны руками в config.py. Первая у Aave переменная и уезжает от ручного
числа (проверка 13.12.2026: в пуле 4,15% против 5,9% в конфиге), вторая почти
целиком эмиссионная и гуляет в разы (295% живое против 225% в среднем за 30
дней). В карри при этом уходит среднее, а не живой выброс.

Что откуда:
- ставка займа: Aave v3 Pool, getReserveData(asset) → currentVariableBorrowRate
  в ray (1e27). RPC-слой берём из wallet.py — там уже ретраи и список узлов.
- доходность фарма: DeFiLlama yields (yields.llama.fi/pools); пара токенов
  берётся из позиций кошелька в Zerion, а не выбирается вручную.

Правила, которые нельзя терять:
- сеть молчит → возвращаем None и НЕ выдумываем число; вызывающий код
  подставляет ручное значение с явной меткой (см. resolve);
- в карри идёт среднее за 30 дней (apyMean30d), живое значение показывается
  рядом и помечается;
- несколько подходящих пулов или ни одного → это не результат: возвращаем None
  с причиной в поле reason, чтобы в дашборде была видна причина, а не 0.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone

from .config import RATES
from .wallet import AAVE_V3_POOL, RPC, _rpc

RAY = 10**27
SEL_GET_RESERVE_DATA = "0x35ea6a75"  # getReserveData(address)
# Индексы слов в ответе getReserveData (после bitmap-конфигурации).
_WORD_LIQUIDITY_RATE = 2
_WORD_VARIABLE_BORROW_RATE = 4
_MIN_WORDS = 5

# Адреса заёмных активов, ставку по которым читаем.
AAVE_ASSETS: dict[tuple[str, str], str] = {
    ("arbitrum", "USDC"): "0xaf88d065e77c8cC2239327C5EDb3A432268e5831",
    ("base", "USDC"): "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
}

YIELDS_URL = "https://yields.llama.fi/pools"

# Проект в DeFiLlama, чей пул считаем «фармом».
FARM_PROJECT = "fables"
# Сеть пула фарма (DeFiLlama пишет человекочитаемое имя).
FARM_CHAIN = "Robinhood Chain"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ray_to_pct(ray: int | float | None) -> float | None:
    """Процентная ставка Aave из ray (1e27) в проценты годовых."""
    if ray is None:
        return None
    return float(ray) / RAY * 100


def words_from_hex(payload: str) -> list[int]:
    """Ответ eth_call → список 32-байтных слов."""
    if not isinstance(payload, str) or not payload.startswith("0x"):
        raise ValueError("ответ RPC не похож на hex")
    raw = payload[2:]
    if len(raw) < _MIN_WORDS * 64:
        raise ValueError("ответ RPC короче ожидаемой структуры getReserveData")
    return [int(raw[i : i + 64], 16) for i in range(0, len(raw) - len(raw) % 64, 64)]


def read_aave_borrow_apy(
    asset: str | None = None,
    chain: str | None = None,
    *,
    rpc_call=None,
) -> dict | None:
    """Переменная ставка займа из пула Aave v3. None, если сеть не ответила.

    ``rpc_call`` подменяется в тестах: сигнатура ``(urls, method, params) -> str``.
    """
    asset = asset or RATES["sources"]["aave_asset"]
    chain = chain or RATES["sources"]["aave_chain"]
    token = AAVE_ASSETS.get((chain, asset))
    if not token:
        return None
    pool = AAVE_V3_POOL.get(chain)
    if not pool:
        return None
    call = rpc_call or _rpc
    data = SEL_GET_RESERVE_DATA + token.lower().replace("0x", "").rjust(64, "0")
    try:
        result = call(RPC.get(chain, []), "eth_call", [{"to": pool, "data": data}, "latest"])
        words = words_from_hex(result)
    except Exception:
        return None
    return {
        "asset": asset,
        "chain": chain,
        "apy_pct": ray_to_pct(words[_WORD_VARIABLE_BORROW_RATE]),
        "supply_apy_pct": ray_to_pct(words[_WORD_LIQUIDITY_RATE]),
        "source": f"Aave v3 Pool {pool}: getReserveData({asset})",
        "read_at": _now(),
    }


def fetch_yields(*, opener=None, timeout: int = 60, tries: int = 3) -> list[dict]:
    """Список пулов DeFiLlama. Кидает RuntimeError, если не получилось."""
    last = "нет попыток"
    for attempt in range(tries):
        try:
            if opener is not None:
                payload = opener(YIELDS_URL, timeout)
            else:
                with urllib.request.urlopen(YIELDS_URL, timeout=timeout) as resp:
                    payload = json.load(resp)
            return list(payload["data"])
        except Exception as exc:  # таймаут, 5xx, битый JSON
            last = f"{type(exc).__name__}: {exc}"[:160]
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
    raise RuntimeError(f"DeFiLlama недоступен: {last}")


def fables_pairs_from_positions(rows: list[dict]) -> list[tuple[str, str]]:
    """Пары токенов фарма по позициям кошелька: депозиты протокола Fables."""
    tokens: list[str] = []
    for row in rows:
        if FARM_PROJECT not in str(row.get("protocol", "")).lower():
            continue
        if str(row.get("kind", "")) == "reward":  # награды — не состав пула
            continue
        symbol = str(row.get("symbol", "")).strip()
        if symbol:
            tokens.append(symbol)
    unique = sorted({t.upper() for t in tokens})
    if len(unique) < 2:
        return []
    return [(unique[0], unique[1])]


def _pair_of_symbol(symbol: str) -> frozenset[str]:
    parts = str(symbol or "").upper().replace("/", "-").split("-")
    return frozenset(p.strip() for p in parts if p.strip())


def match_fables_pool(
    pools: list[dict], pair: tuple[str, str], chain: str = FARM_CHAIN
) -> dict | None:
    """Пул фарма по паре токенов и сети. None, если не нашёлся или их несколько."""
    want = frozenset(t.upper() for t in pair)
    if len(want) < 2:
        return None
    hits = [
        p
        for p in pools
        if str(p.get("project", "")).lower() == FARM_PROJECT
        and str(p.get("chain", "")).lower() == chain.lower()
        and _pair_of_symbol(p.get("symbol", "")) == want
    ]
    if len(hits) != 1:  # ноль — нет пула, больше одного — неоднозначность
        return None
    return hits[0]


def read_fables_farm_apy(
    pairs: list[tuple[str, str]] | None = None,
    *,
    pools: list[dict] | None = None,
    chain: str = FARM_CHAIN,
) -> dict | None:
    """Доходность пула фарма: среднее за 30 дней для расчёта + живое рядом."""
    data = pools if pools is not None else fetch_yields()
    chosen: dict | None = None
    for pair in pairs or []:
        found = match_fables_pool(data, pair, chain)
        if found is not None:
            chosen = found
            break
    if chosen is None:
        return None
    base = chosen.get("apyBase")
    reward = chosen.get("apyReward")
    return {
        "pool_id": chosen.get("pool"),
        "symbol": chosen.get("symbol"),
        "chain": chosen.get("chain"),
        "apy_live_pct": _as_float(chosen.get("apy")),
        "apy_mean30d_pct": _as_float(chosen.get("apyMean30d")),
        "apy_base_pct": _as_float(base),
        "apy_reward_pct": _as_float(reward),
        # весь доход — эмиссия токена-награды, в базовой части ничего нет
        "emission_only": base in (None, 0) and bool(reward),
        "outlier": bool(chosen.get("outlier")),
        "tvl_usd": _as_float(chosen.get("tvlUsd")),
        "source": f"DeFiLlama yields: {chosen.get('project')} {chosen.get('symbol')} ({chosen.get('chain')})",
        "read_at": _now(),
    }


def _as_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def carry_value(farm: dict | None) -> float | None:
    """Число, которое идёт в расчёт карри: среднее за 30 дней, а не живое."""
    if not farm:
        return None
    return farm.get("apy_mean30d_pct")


def flags_of(farm: dict | None) -> list[str]:
    """Метки качества доходности для подписи в интерфейсе."""
    if not farm:
        return []
    marks: list[str] = []
    if farm.get("emission_only"):
        marks.append("эмиссия")
    if farm.get("outlier"):
        marks.append("выброс")
    return marks


def resolve(
    live: dict | None,
    manual_value: float,
    *,
    value_key: str = "apy_pct",
    manual_label: str = "вручную из config.py",
    extra_flags: list[str] | None = None,
) -> dict:
    """Что показывать в поле: живое число с источником или ручное с меткой.

    Возвращает словарь: value, label (``сеть`` / ``вручную``), detail,
    read_at, flags. Сеть молчит → value = manual_value и явная метка, пустых
    полей не остаётся.
    """
    value = live.get(value_key) if live else None
    if value is None:
        return {
            "value": float(manual_value),
            "label": "вручную",
            "detail": manual_label,
            "read_at": None,
            "flags": list(extra_flags or []) + ["источник не ответил"],
        }
    return {
        "value": float(value),
        "label": "сеть",
        "detail": live.get("source", ""),
        "read_at": live.get("read_at"),
        "flags": list(extra_flags or []),
    }


def age_hours(read_at: str | None) -> float | None:
    """Сколько часов назад прочитано значение."""
    if not read_at:
        return None
    try:
        when = datetime.fromisoformat(read_at)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() / 3600


def snapshot(addresses: list[str] | None = None) -> dict:
    """Оба числа одной пачкой: ставка займа и доходность фарма.

    Любая из частей может прийти None — это нормальный фолбэк, а не ошибка.
    Пару токенов сначала ищем у кошелька, и только если её там нет — берём
    запасную из config.py, помечая это отдельно.
    """
    borrow = read_aave_borrow_apy(
        asset=RATES["sources"]["aave_asset"], chain=RATES["sources"]["aave_chain"]
    )
    farm: dict | None = None
    reason = ""
    pairs: list[tuple[str, str]] = []
    pair_source = "запасная пара из config.py"
    try:
        if addresses:
            from .zerion import _position_rows

            rows: list[dict] = []
            for address in addresses:
                try:
                    rows.extend(_position_rows(address))
                except Exception:
                    continue
            pairs = fables_pairs_from_positions(rows)
            if pairs:
                pair_source = "пара из позиций кошелька"
        if not pairs:
            fallback = tuple(RATES["fallback_pair"])
            pairs = [(str(fallback[0]), str(fallback[1]))]
            pair_source = "запасная пара из config.py"
        farm = read_fables_farm_apy(pairs, chain=RATES["sources"]["farm_chain"])
        if farm is None:
            reason = f"пул фарма по паре {pairs[0][0]}/{pairs[0][1]} не сопоставился"
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:160]
    return {
        "borrow": borrow,
        "farm": farm,
        "pairs": pairs,
        "pair_source": pair_source,
        "farm_reason": reason,
    }


def rate_fields(borrow_live: dict | None = None, farm_live: dict | None = None,
                manual: dict | None = None) -> dict:
    """Поля для интерфейса: значение, метка, источник, время, метки качества.

    ``borrow`` идёт в карри как есть, ``farm`` — среднее за 30 дней; живое
    значение фарма возвращается отдельно (``farm_live_pct``), чтобы показать
    его рядом, но не считать по нему.
    """
    manual = manual or RATES["manual"]
    farm = resolve(
        farm_live,
        float(manual["farm_apy"]),
        value_key="apy_mean30d_pct",
        manual_label="вручную из config.py",
        extra_flags=flags_of(farm_live),
    )
    return {
        "borrow": resolve(borrow_live, float(manual["borrow_apy"])),
        "farm": farm,
        "farm_live_pct": (farm_live or {}).get("apy_live_pct"),
        "farm_outlier": bool((farm_live or {}).get("outlier")),
    }
