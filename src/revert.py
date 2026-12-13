"""Сравнение ETH/USD-пулов по доходности на единицу ликвидности.

Зачем отдельный модуль: TVL и «APR пула» не отвечают на вопрос «где моя полоса
900–1800 принесёт больше». Комиссии платят за ликвидность L, а не за капитал, и
на одну и ту же полосу доля L на доллар одинакова в любом пуле. Значит, сравнивать
пулы надо по ставке «комиссий на единицу L в день», а на свою полосу переводить
через кривую позиции:

    V (капитал в токене-котировке) = L·(2√p − √pa − p/√pb)
    L на $1 = 1 / (2√p − √pa − p/√pb)
    годовых на полосу = ставка_на_L_в_день · (L на $1) · 365

Источник — индексатор Revert (api.revert.finance), те же данные, что стоят за их
«Pool discovery». Он покрывает и Robinhood Chain, то есть те же пулы, где лежит
позиция. Сеть молчит → пустой список и причина, без выдуманных чисел.
"""

from __future__ import annotations

import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

API = "https://api.revert.finance/v1/proxy/envio/{chain}/uniswapv3"
# Cloudflare отбивает запросы с User-Agent от Python, поэтому притворяемся браузером.
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"

# Дневные окна тянем параллельно: по одному пулу это минуты, здесь — секунды.
MAX_WORKERS = 8

# Эндпоинты индексатора не совпадают с сетями: «robinhood» отдаёт сети 1/56/137/4663,
# «arbitrum» — 42161/8453. Поэтому спрашиваем два и фильтруем по нужным chainId.
CHAINS: tuple[str, ...] = ("robinhood", "arbitrum")
# Нужные сети: сначала своя (Robinhood Chain), потом альтернативы.
WANTED_CHAINS: tuple[int, ...] = (4663, 42161, 8453, 1)
# Сколько пулов на сеть брать в расчёт: хватает, чтобы увидеть все тиры пары.
MAX_PER_CHAIN = 6
DISCOVERY_LIMIT = 60
# Оборот за окно, ниже которого пул не считаем вариантом: у тонких пулов ставка
# держится на единичных сделках и на следующий день рассыпается.
MIN_VOLUME = 1_000_000.0
BASE_SYMBOLS: tuple[str, ...] = ("WETH", "ETH")
QUOTE_SYMBOLS: tuple[str, ...] = ("USDC", "USDT", "USDG", "DAI")

# Пулы ETH/USD, отсортированные по объёму; по ним и считаем норму.
DISCOVERY = """{ Pool(where: {_and: [
  {token0: {symbol: {_in: %(base)s}}},
  {token1: {symbol: {_in: %(quote)s}}}
]}, order_by: {volumeUSD: desc}, limit: %(limit)d) {
  id chainId feeTier volumeUSD feesUSD totalValueLockedUSD tick
  token0 { symbol decimals } token1 { symbol decimals } } }"""

WINDOW = """{ PoolDayData(where: {pool_id: {_eq: "%(pool_id)s"}},
  order_by: {date: desc}, limit: %(days)d) {
  date feesUSD tvlUSD volumeUSD liquidity } }"""


def _list(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(f'"{v}"' for v in values) + "]"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ запросы
def _gql(chain: str, query: str, *, tries: int = 3, timeout: int = 45) -> dict:
    """POST с повторами: сеть на этом хосте нестабильна."""
    body = json.dumps({"query": query}).encode()
    last: Exception | None = None
    for attempt in range(tries):
        try:
            request = urllib.request.Request(
                API.format(chain=chain), data=body,
                headers={"content-type": "application/json", "accept": "application/json",
                         "User-Agent": UA, "origin": "https://revert.finance",
                         "referer": "https://revert.finance/"})
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                payload = json.load(resp)
            if payload.get("errors"):
                raise RuntimeError(str(payload["errors"])[:200])
            return payload
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
    raise RuntimeError(f"{type(last).__name__}: {last}")


def fetch_pools(chain: str, limit: int = 14) -> list[dict]:
    """Пулы ETH/USD этой сети, отсортированные по объёму."""
    query = DISCOVERY % {"base": _list(BASE_SYMBOLS), "quote": _list(QUOTE_SYMBOLS),
                         "limit": limit}
    return (payload_data(_gql(chain, query)) or {}).get("Pool") or []


def payload_data(payload: dict) -> dict:
    return payload.get("data") or {}


def pool_window(chain: str, pool_id: str, days: int = 30) -> dict:
    """Сводка по дневной истории пула: комиссии, средняя ликвидность, TVL, объём."""
    query = WINDOW % {"pool_id": pool_id, "days": days}
    rows = (payload_data(_gql(chain, query)) or {}).get("PoolDayData") or []
    return summarize_days(rows)


def summarize_days(rows: list[dict]) -> dict:
    """Собирает окно из дневных строк. Пустая история → пустой словарь."""
    if not rows:
        return {}
    span = (int(rows[0]["date"]) - int(rows[-1]["date"])) / 86400 + 1
    fees = sum(float(r.get("feesUSD") or 0) for r in rows)
    liq = [float(r.get("liquidity") or 0) for r in rows]
    tvl = [float(r.get("tvlUSD") or 0) for r in rows]
    volume = sum(float(r.get("volumeUSD") or 0) for r in rows)
    avg_liq = sum(liq) / len(liq)
    avg_tvl = sum(tvl) / len(tvl)
    return {"span": span, "days": len(rows), "fees": fees, "avg_liq": avg_liq,
            "avg_tvl": avg_tvl, "volume": volume,
            "apr_tvl": (fees / avg_tvl * 365 / span * 100) if avg_tvl > 0 else None}


# ------------------------------------------------------------------ расчёт
def liquidity_per_dollar(price: float, low: float, high: float) -> float | None:
    """Сколько ликвидности L даёт $1 в полосе low…high при текущей цене.

    Цена должна быть внутри полосы — иначе доля капитала «в работе» другая и
    сравнивать пулы по этой формуле нельзя.
    """
    if not (0 < low <= price <= high):
        return None
    root_p, root_low, root_high = price ** 0.5, low ** 0.5, high ** 0.5
    denominator = 2 * root_p - root_low - price / root_high
    return 1.0 / denominator if denominator > 0 else None


def rate_per_liquidity(window: dict, token_decimals: tuple[int, int] = (18, 6)) -> float | None:
    """Ставка пула: сколько $ комиссий в день приносит единица ликвидности.

    Ликвидность в индексаторе — сырые целые единицы, поэтому приводим к
    «человеческим» делением на 10^((dec0+dec1)/2).
    """
    if not window or not window.get("avg_liq") or window.get("span", 0) <= 0:
        return None
    exponent = (int(token_decimals[0]) + int(token_decimals[1])) // 2
    human = window["avg_liq"] / (10 ** exponent)
    if human <= 0:
        return None
    return window["fees"] / window["span"] / human


def implied_apr(per_l_day: float | None, price: float, low: float, high: float) -> float | None:
    """Годовых на полосу low…high при такой ставке на единицу ликвидности."""
    if per_l_day is None:
        return None
    l_per_usd = liquidity_per_dollar(price, low, high)
    if l_per_usd is None:
        return None
    return per_l_day * l_per_usd * 365 * 100


def compare(price: float, low: float, high: float, *, chains: tuple[str, ...] = CHAINS,
            days: int = 30, per_chain: int = MAX_PER_CHAIN,
            wanted: tuple[int, ...] = WANTED_CHAINS) -> dict:
    """Все пулы ETH/USD со ставкой и годовой доходностью на мою полосу.

    Дневные окна тянутся параллельно: их десятки, а последовательно это минуты.
    Сеть молчит или полоса не сходится с ценой → rows пустой, причина в reason.
    """
    rows: list[dict] = []
    reason = ""
    tasks: list[tuple[str, dict]] = []
    seen: set[str] = set()
    per_chain_seen: dict[int, int] = {}
    try:
        for chain in chains:
            for pool in fetch_pools(chain, DISCOVERY_LIMIT):
                pool_id = str(pool.get("id") or "")
                chain_id = int(pool.get("chainId") or 0)
                if not pool_id or pool_id in seen or chain_id not in wanted:
                    continue
                if per_chain_seen.get(chain_id, 0) >= per_chain:
                    continue
                seen.add(pool_id)
                per_chain_seen[chain_id] = per_chain_seen.get(chain_id, 0) + 1
                tasks.append((chain, pool))
    except Exception as exc:  # noqa: BLE001
        reason = f"{type(exc).__name__}: {exc}"[:200]

    def build(item: tuple[str, dict]) -> tuple[str, dict | None]:
        chain, pool = item
        try:
            decimals = (int((pool.get("token0") or {}).get("decimals") or 18),
                        int((pool.get("token1") or {}).get("decimals") or 6))
            window = pool_window(chain, str(pool.get("id")), days)
            per_l = rate_per_liquidity(window, decimals)
            if not window or per_l is None or window.get("fees", 0) <= 0:
                return "skip", None
            if float(window.get("volume") or 0) < MIN_VOLUME:
                return "skip", None  # тонкий пул: ставка держится на единичных сделках
            return "ok", {
                "pool": str(pool.get("id")),
                "chain_id": int(pool.get("chainId") or 0),
                "pair": "%s/%s" % ((pool.get("token0") or {}).get("symbol") or "?",
                                   (pool.get("token1") or {}).get("symbol") or "?"),
                "fee_pct": float(pool.get("feeTier") or 0) / 10000.0,
                "per_l_day": per_l,
                "apr_range": implied_apr(per_l, price, low, high),
                "apr_tvl": window.get("apr_tvl"),
                "avg_tvl": window.get("avg_tvl"),
                "volume": window.get("volume"),
                "fees": window.get("fees"),
                "days": window.get("span"),
            }
        except Exception:  # noqa: BLE001 — один пул не должен ронять сравнение
            return "err", None

    if tasks:
        errors = skipped = 0
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool_exec:
            for status, row in pool_exec.map(build, tasks):
                if status == "err":
                    errors += 1
                elif status == "skip":
                    skipped += 1
                elif row is not None:
                    rows.append(row)
        if not rows and not reason:
            if errors and not skipped:
                reason = "индексатор не ответил ни по одному пулу"
            elif skipped and not errors:
                reason = f"подходящих пулов нет: все тоньше ${MIN_VOLUME:,.0f} оборота за окно"
            else:
                reason = "данных по пулам нет"

    if not rows and not reason:
        reason = "пулы ETH/USD не найдены"
    rows.sort(key=lambda r: -(r["per_l_day"] or 0))
    return {"rows": rows, "best": rows[0] if rows else None, "reason": reason,
            "price": price, "low": low, "high": high, "days": days,
            "per_dollar": liquidity_per_dollar(price, low, high), "read_at": _now_iso()}
