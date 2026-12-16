"""Позиции в концентрированной ликвидности типа Uniswap V3 — прямо с цепи.

Зачем отдельный модуль: Fables читается своей линзой (`src/fables.py`), а Uniswap
V3 и Aerodrome Slipstream — обычные NFT-позиции: индексатора позиций у них нет, и
«доходность пула» к позиции неприменима (комиссии платят за ликвидность внутри
полосы, а не за капитал). Считаем по позиции, той же формулой, что и для Fables:

    APR = (собранные + накопленные) / капитал / возраст

Накопленные берём не «на глаз», а по правилу самого пула:

    uncollected = L · (feeGrowthInside − feeGrowthInsideLast) / 2¹²⁸ + tokensOwed

feeGrowthInside собирается из feeGrowthGlobal и feeGrowthOutside на границах полосы,
и правило зависит от того, где сейчас тик:

    тик < нижней границы  → fg_inside = fg_global − fg_outside_lower − 0
    тик ≥ верхней границы → fg_inside = fg_global − 0 − fg_outside_upper
    тик внутри полосы     → fg_inside = fg_global − fg_outside_lower − fg_outside_upper

Возраст позиции: время минта берём из `data/cl_positions.json` (файл заполняется
автоматически при первом замере) или, если его нет, отсчитываем от первого
наблюдения — и подписываем это в интерфейсе, чтобы цифра не читалась как точная.

Список позиций не хардкодим: перебираем NFT, принадлежащие кошельку, и берём те,
где ликвидность больше нуля. Добавил позицию — она появляется сама.
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

from .env import get
from .wallet import RPC, _rpc

OPENED_PATH = Path(__file__).resolve().parent.parent / "data" / "cl_positions.json"

# Где искать позиции. Один вход = один менеджер позиций; смена площадки = строка.
VENUES: tuple[dict, ...] = (
    {"venue": "Uniswap v3", "chain": "arbitrum", "chain_id": 42161,
     "npm": "0xC36442b4a4522E871399CD717aBDD847Ab11FE88",
     "factory": "0x1F98431c8aD98523631AE4a59f267346ea31F984",
     # ticks() у Uniswap V3: (liqGross, liqNet, fgOutside0, fgOutside1, …)
     "outside_index": 2,
     "tier_arg": "fee"},
    {"venue": "Aerodrome Slipstream", "chain": "base", "chain_id": 8453,
     "npm": "0x4857db576Ee0e45f10525EC59527BFD10BeeC60b",
     "factory": "0x9cB220581b91B0c83223012fE69688b92aD07a76",
     # у Slipstream между ликвидностью и fgOutside стоит stakedLiquidityNet
     "outside_index": 3,
     "tier_arg": "tickSpacing"},
)

# Селекторы keccak256 от сигнатур (проверяются на цепи в тесте: неверный селектор
# почти всегда упирается в реверт, поэтому живая проверка надёжнее пересчёта).
SEL = {
    "balanceOf": "0x70a08231",          # balanceOf(address)
    "tokenOfOwnerByIndex": "0x2f745c59",  # tokenOfOwnerByIndex(address,uint256)
    "positions": "0x99fbab88",          # positions(uint256)
    "slot0": "0x3850c7bd",              # slot0()
    "liquidity": "0x1a686502",          # liquidity()
    "feeGrowthGlobal0": "0xf3058399",   # feeGrowthGlobal0X128()
    "feeGrowthGlobal1": "0x46141319",   # feeGrowthGlobal1X128()
    "ticks": "0xf30dba93",              # ticks(int24)
    "decimals": "0x313ce567",           # decimals()
    "symbol": "0x95d89b41",             # symbol()
    "token0": "0x0dfe1681",
    "token1": "0xd21220a7",
    "factory": "0xc45a0155",
    "getPool": "0x1698ee82",            # getPool(address,address,uint24|int24)
    "fee": "0xddca3f43",                # fee()
    "tickSpacing": "0xd0c93a7c",        # tickSpacing()
}

Q128 = 1 << 128
PAIR_FILTER = ("WETH", "ETH")  # какие базовые активы берём (котировка — стейбл)


# ------------------------------------------------------------------ утилиты
def _word(value: int) -> str:
    return f"{value & ((1 << 256) - 1):064x}"


def _addr_word(address: str) -> str:
    return str(address).lower().replace("0x", "").rjust(64, "0")


def _words(hexdata: str) -> list[int]:
    raw = bytes.fromhex(hexdata[2:] if hexdata.startswith("0x") else hexdata)
    return [int.from_bytes(raw[i:i + 32], "big") for i in range(0, len(raw) - 31, 32)]


def _signed(value: int, bits: int = 24) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >= (1 << (bits - 1)) else value


def _call(chain: str, to: str, data: str, *, tries: int = 3) -> str:
    last: Exception | None = None
    for attempt in range(tries):
        try:
            out = _rpc(RPC[chain], "eth_call", [{"to": to, "data": data}, "latest"])
            if isinstance(out, str) and out.startswith("0x"):
                return out
            raise RuntimeError(f"неожиданный ответ: {str(out)[:60]}")
        except Exception as exc:  # сеть нестабильна — пробуем ещё
            last = exc
    raise RuntimeError(f"{type(last).__name__}: {last}")


def decode_string(hexdata: str) -> str:
    r = hexdata[2:] if hexdata.startswith("0x") else hexdata
    if len(r) < 128:
        return ""
    off = int(r[:64], 16)
    length = int(r[off * 2:off * 2 + 64], 16)
    return bytes.fromhex(r[off * 2 + 64:off * 2 + 64 + length * 2]).decode("utf-8", "replace")


def decode_position(hexdata: str) -> dict:
    """Разбор positions(uint256). Порядок полей из ABI, менять нельзя."""
    w = _words(hexdata)
    return {
        "token0": "0x" + f"{w[2]:040x}",
        "token1": "0x" + f"{w[3]:040x}",
        "tier": int(w[4]),                     # fee (Uniswap) либо tickSpacing (Slipstream)
        "tick_lower": _signed(w[5]),
        "tick_upper": _signed(w[6]),
        "liquidity": int(w[7]),
        "fee_growth_inside0_last": int(w[8]),
        "fee_growth_inside1_last": int(w[9]),
        "tokens_owed0": int(w[10]),
        "tokens_owed1": int(w[11]),
    }


def decode_slot0(hexdata: str) -> dict:
    w = _words(hexdata)
    return {"sqrt_price_x96": int(w[0]), "tick": _signed(w[1])}


def fee_growth_inside(current: int, lower: int, upper: int,
                      fg_global: int, fg_lower: int, fg_upper: int) -> int:
    """Правило Uniswap V3: сколько комиссий накопилось внутри полосы.

    Чистая функция — её и проверяем тестом: ошибка здесь тихо искажает все
    комиссии позиции, не ломая при этом вывод.
    """
    if current < lower:
        below, above = fg_lower, 0
    elif current >= upper:
        below, above = 0, fg_upper
    else:
        below, above = fg_lower, fg_upper
    return (fg_global - below - above) % (1 << 256)


def uncollected(liquidity: int, growth_inside0: int, last0: int, owed0: int,
                growth_inside1: int, last1: int, owed1: int) -> tuple[int, int]:
    """Несобранные комиссии в единицах токенов (до деления на decimals)."""
    delta0 = (growth_inside0 - last0) % (1 << 256)
    delta1 = (growth_inside1 - last1) % (1 << 256)
    amount0 = liquidity * delta0 // Q128 + owed0
    amount1 = liquidity * delta1 // Q128 + owed1
    return amount0, amount1


def price_in_quote(tick: int, decimals0: int, decimals1: int) -> float:
    """Цена базового актива в токене-котировке (котировка — стейбл, так что это $)."""
    return 1.0001 ** tick * 10 ** (decimals0 - decimals1)


# ------------------------------------------------------- время открытия
def load_opened() -> dict:
    try:
        raw = json.loads(OPENED_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save_opened(data: dict) -> None:
    OPENED_PATH.parent.mkdir(parents=True, exist_ok=True)
    OPENED_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")


def opened_at(venue: dict, token_id: int) -> str | None:
    """Время минта позиции: из файла-якоря (заполняет суточная задача)."""
    return (load_opened().get(f"{venue['chain']}:{token_id}") or {}).get("opened_at")


def read_claimed(venue: dict, token_id: int) -> float:
    """Забранные ранее комиссии, в долларах.

    Из позиции их не видно: после сбора пул обнуляет «накопленное», и заработок
    исчез бы из доходности. Поэтому сумму сбора храним в файле-якоре и добавляем к
    накопленному — иначе доходность после первого сбора занижалась бы.
    """
    record = load_opened().get(f"{venue['chain']}:{token_id}") or {}
    try:
        return float(record.get("claimed_usd") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def first_seen_map(records: list[dict] | None = None) -> dict:
    """Первый замер по каждой позиции из истории — запасной якорь возраста.

    Нужен, когда время минта неизвестно: тогда возраст считаем от первого
    наблюдения и подписываем это в интерфейсе, а не выдаём за точный.
    """
    out: dict[str, str] = {}
    for record in records or []:
        key = str(record.get("key") or "")
        if key and key not in out:
            out[key] = str(record.get("read_at") or record.get("date") or "")
    return out


# ------------------------------------------------------------------ чтение
def owned_token_ids(venue: dict, owner: str) -> list[int]:
    balance = int(_call(venue["chain"], venue["npm"], SEL["balanceOf"] + _addr_word(owner)), 16)
    ids = []
    for i in range(balance):
        raw = _call(venue["chain"], venue["npm"],
                    SEL["tokenOfOwnerByIndex"] + _addr_word(owner) + _word(i))
        ids.append(int(raw, 16))
    return ids


def read_position(venue: dict, token_id: int) -> dict:
    """Состояние позиции и её пула: капитал, комиссии, доля активной ликвидности."""
    chain = venue["chain"]
    pos = decode_position(_call(chain, venue["npm"], SEL["positions"] + _word(token_id)))
    if pos["liquidity"] <= 0:
        return {**pos, "token_id": token_id, "venue": venue["venue"], "chain": chain,
                "chain_id": venue["chain_id"], "closed": True}

    token0, token1 = pos["token0"], pos["token1"]
    decimals0 = int(_call(chain, token0, SEL["decimals"]), 16)
    decimals1 = int(_call(chain, token1, SEL["decimals"]), 16)
    symbol0 = decode_string(_call(chain, token0, SEL["symbol"])) or "?"
    symbol1 = decode_string(_call(chain, token1, SEL["symbol"])) or "?"

    tier_value = pos["tier"]
    pool = "0x" + _call(chain, venue["factory"],
                        SEL["getPool"] + _addr_word(token0) + _addr_word(token1)
                        + _word(tier_value))[-40:]

    slot0 = decode_slot0(_call(chain, pool, SEL["slot0"]))
    pool_liquidity = int(_call(chain, pool, SEL["liquidity"]), 16)
    fg0 = int(_call(chain, pool, SEL["feeGrowthGlobal0"]), 16)
    fg1 = int(_call(chain, pool, SEL["feeGrowthGlobal1"]), 16)

    outside = venue["outside_index"]
    lower_ticks = _words(_call(chain, pool, SEL["ticks"] + _word(pos["tick_lower"])))
    upper_ticks = _words(_call(chain, pool, SEL["ticks"] + _word(pos["tick_upper"])))
    inside0 = fee_growth_inside(slot0["tick"], pos["tick_lower"], pos["tick_upper"],
                                fg0, lower_ticks[outside], upper_ticks[outside])
    inside1 = fee_growth_inside(slot0["tick"], pos["tick_lower"], pos["tick_upper"],
                                fg1, lower_ticks[outside + 1], upper_ticks[outside + 1])
    unclaimed0, unclaimed1 = uncollected(pos["liquidity"], inside0,
                                        pos["fee_growth_inside0_last"], pos["tokens_owed0"],
                                        inside1, pos["fee_growth_inside1_last"], pos["tokens_owed1"])

    sqrt_price = slot0["sqrt_price_x96"] / 2 ** 96
    price_raw = sqrt_price ** 2
    p_lower, p_upper = 1.0001 ** pos["tick_lower"], 1.0001 ** pos["tick_upper"]
    liq = pos["liquidity"]
    if price_raw <= p_lower:
        amount0 = liq * (1 / math.sqrt(p_lower) - 1 / math.sqrt(p_upper))
        amount1 = 0.0
    elif price_raw >= p_upper:
        amount0 = 0.0
        amount1 = liq * (math.sqrt(p_upper) - math.sqrt(p_lower))
    else:
        amount0 = liq * (1 / math.sqrt(price_raw) - 1 / math.sqrt(p_upper))
        amount1 = liq * (math.sqrt(price_raw) - math.sqrt(p_lower))

    price = price_in_quote(slot0["tick"], decimals0, decimals1)
    # Капитал: amount0 и amount1 — в «сырых» единицах, поэтому цену берём тоже
    # сырую (token1 за token0), а на decimals делим один раз — по котировке.
    capital = (amount0 * price_raw + amount1) / (10 ** decimals1)

    return {
        **pos,
        "token_id": token_id,
        "venue": venue["venue"],
        "chain": chain,
        "chain_id": venue["chain_id"],
        "pool": pool,
        "tier_value": tier_value,
        "tier_arg": venue["tier_arg"],
        "symbol0": symbol0,
        "symbol1": symbol1,
        "decimals0": decimals0,
        "decimals1": decimals1,
        "tick": slot0["tick"],
        "in_range": pos["tick_lower"] <= slot0["tick"] <= pos["tick_upper"],
        "ticks_to_lower": slot0["tick"] - pos["tick_lower"],
        "ticks_to_upper": pos["tick_upper"] - slot0["tick"],
        "amount0": amount0 / 10 ** decimals0,
        "amount1": amount1 / 10 ** decimals1,
        "capital_usd": capital,
        "price_quote": price,
        "unclaimed_usd": (unclaimed0 / 10 ** decimals0 * price) + unclaimed1 / 10 ** decimals1,
        "unclaimed0": unclaimed0,
        "unclaimed1": unclaimed1,
        "pool_liquidity": pool_liquidity,
        "share_of_active_pct": (liq / pool_liquidity * 100) if pool_liquidity else 0.0,
        "closed": False,
    }


def build_row(venue: dict, token_id: int, now: int, *, first_seen: str | None = None) -> dict:
    """Строка позиции в том же виде, что отдаёт Fables, — общий столбец и график."""
    state = read_position(venue, token_id)
    if state.get("closed"):
        # Закрытую позицию в таблицу не пускаем и ничего по ней не считаем: капитал
        # выведен, комиссии собраны — рядом с живой доходностью это только шум.
        return {"venue": state["venue"], "chain": state["chain"],
                "token_id": token_id, "closed": True, "pool_id": "",
                "pair": "", "base_symbol": "", "status": "закрыта"}
    anchor = opened_at(venue, token_id) or first_seen
    days = None
    if anchor:
        try:
            opened = datetime.fromisoformat(anchor)
            if opened.tzinfo is None:
                opened = opened.replace(tzinfo=timezone.utc)
            days = max((now - int(opened.timestamp())) / 86400.0, 1e-9)
        except ValueError:
            days = None
    claimed = read_claimed(venue, token_id)
    fees = claimed + state["unclaimed_usd"]
    status = "вне диапазона" if not state["in_range"] else "в диапазоне"
    return {
        "venue": state["venue"],
        "chain": state["chain"],
        "chain_id": state["chain_id"],
        "token_id": token_id,
        "key": f"{state['chain']}:{token_id}",
        "pool_id": state["pool"],
        "pool": state["pool"],
        "pair": f"{state['symbol0']}/{state['symbol1']}",
        "range_id": str(token_id),
        "status": status,
        "in_range": bool(state["in_range"]),
        "days": days,
        "age_from_first_seen": anchor is not None and opened_at(venue, token_id) is None,
        "capital_usd": state["capital_usd"],
        "claimed_usd": claimed,
        "unclaimed_usd": state["unclaimed_usd"],
        "fees_usd": fees,
        "apr_pct": (fees / state["capital_usd"] * 365 / days * 100)
        if (days and state["capital_usd"] > 0) else None,
        "amount0": state["amount0"],
        "amount1": state["amount1"],
        "base_symbol": state["symbol0"],
        "quote_symbol": state["symbol1"],
        "decimals0": state["decimals0"],
        "decimals1": state["decimals1"],
        "price_quote": state["price_quote"],
        "tick": state["tick"],
        "tick_lower": state["tick_lower"],
        "tick_upper": state["tick_upper"],
        "share_of_active_pct": state["share_of_active_pct"],
        "ticks_to_lower": state["ticks_to_lower"],
        "ticks_to_upper": state["ticks_to_upper"],
        "claim_fee_bps": 0,
        "tier": state["tier_value"],
        "tier_arg": state["tier_arg"],
        "closed": bool(state["closed"]),
    }


def venues_for_chain(chain: str | None = None) -> list[dict]:
    return [v for v in VENUES if chain is None or v["chain"] == chain]


def portfolio(addresses: list[str], *, first_seen: dict | None = None) -> dict:
    """Позиции по всем площадкам и кошелькам. Сеть молчит → пусто и причина."""
    now = int(time.time())
    rows: list[dict] = []
    reason = ""
    first_seen = first_seen or {}
    try:
        for venue in VENUES:
            for address in addresses or []:
                for token_id in owned_token_ids(venue, address):
                    key = f"{venue['chain']}:{token_id}"
                    try:
                        row = build_row(venue, token_id, now, first_seen=first_seen.get(key))
                    except Exception as exc:  # одна позиция не должна ронять список
                        reason = f"{venue['venue']} #{token_id}: {type(exc).__name__}: {exc}"[:200]
                        continue
                    if row["closed"]:
                        continue  # закрытые держим отдельно, в таблицу не мешаем
                    if not any(k in row["base_symbol"].upper() for k in PAIR_FILTER):
                        continue  # не ETH-пары: доходность считается иначе
                    rows.append(row)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:200]
    return {"live": rows, "reason": reason,
            "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
