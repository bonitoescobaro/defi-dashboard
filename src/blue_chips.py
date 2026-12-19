"""Витрина блючип-пулов: лучшие пулы по реальному доходу, по одному на пару.

Источник — публичный API доходностей DefiLlama (`yields.llama.fi/pools`), без
ключа. Там 15 500 пулов, и большинство — либо мусор, либо эмиссионные программы
под никому не известные токены, либо один и тот же пул в пяти вариантах. Витрина
отсекает всё это тремя правилами:

* **только блючипы** — BTC, ETH, HYPE, золото, токенизированные акции и стейблы.
  Токен опознаётся по классу: cbBTC и WBTC — это BTC, а не два разных актива,
  иначе «одна пара» превращается в список из одного и того же;
* **TVL не ниже порога и живая торговля** — иначе 200% годовых на пуле в $3к это
  приманка, а не возможность;
* **одна пара — один пул**, лучший по выбранной метрике. Иначе десятка строк
  целиком уйдёт под ETH/USDC в разных тирах комиссии и на разных сетях.

Ранжируем по `apyBase` — доходу от комиссий, без наград токенами: эмиссия
конечна и кончается ровно тогда, когда ты занёс деньги. Награды идут отдельной
колонкой. Флаг аномалии (`outlier`) не отсекаем, а показываем пометкой: у
DefiLlama он стоит в том числе на пулах WETH/USDC, где APR выглядит подозрительно
высоким, — то есть на тех, которые Сергей и хочет сравнить со своими.
"""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

POOLS_URL = "https://yields.llama.fi/pools"
SNAPSHOT = Path(__file__).resolve().parent.parent / "data" / "blue_chips.json"

# Классы активов: тикер → класс. Варианты одного актива (WBTC, cbBTC, tBTC)
# сводятся в один класс, иначе пара BTC/ETH встретится в витрине трижды.
CLASSES: dict[str, set[str]] = {
    "BTC": {"BTC", "WBTC", "CBBTC", "TBTC", "LBTC", "SOLVBTC", "BTCB"},
    "ETH": {"ETH", "WETH", "WSTETH", "RETH", "STETH", "EETH", "WEETH", "CBETH",
            "OSETH", "RSWETH", "SFRXETH", "EZETH"},
    "HYPE": {"HYPE", "WHYPE", "KHYPE", "LHYPE", "STHYPE", "WSTHYPE", "CBHYPE"},
    "GOLD": {"PAXG", "PAXGY", "PAXGOLD", "XAUT", "XAUT0", "XAUTO", "XAUTUSD"},
    "USDC": {"USDC", "USDCE", "USDC.E"},
    "USDT": {"USDT", "USDT0", "USDTE"},
    "DAI": {"DAI"},
    "USDS": {"USDS", "SUSDS"},
    "USDE": {"USDE", "SUSDE"},
    "FRAX": {"FRAX", "SFRAX"},
    "GHO": {"GHO"},
    "USR": {"USR", "SUSR"},
    "SOL": {"SOL", "WSOL", "JITOSOL", "MSOL", "BNSOL"},
}
# Токенизированные акции: у каждой бумаги своя семья тикеров — xStocks (TSLAx),
# Base (TSLAC), Ondo (TSLAon), Binance (TSLAB), Superstate (SUPERTSLA), плюс
# обёртки W… и доходные Y…. Опознаём по основе плюс разрешённой приставке и
# окончанию: без такого правила «COIN» тянет за собой FARTCOIN и ABRCOIN.
STOCK_BASES = {"AAPL", "AMZN", "GOOGL", "GOOG", "META", "MSFT", "NVDA", "TSLA",
               "SPY", "SPYM", "QQQ", "MSTR", "COIN", "CRCL", "HOOD", "AVGO", "AMD"}
STOCK_PREFIXES = ("W", "SUPER", "Y")
STOCK_SUFFIXES = ("C", "X", "B", "ON", "F")

# Сети: только EVM. Solana и прочие не-EVM исключены сознательно — Сергей там не
# работает, и «возможность», которую нельзя взять теми же кошельками и мостами,
# в витрине только шумит.
CHAINS = (
    "Ethereum", "Base", "Arbitrum", "Optimism", "Polygon",
    "BSC", "Avalanche", "Unichain", "Sonic", "Hyperliquid L1", "Linea", "Scroll",
    "Robinhood Chain",
)

SORTS = {
    "apyBase": "доход от комиссий сейчас",
    "apyMean30d": "средняя за 30 дней",
    "volume": "объём торговли за сутки",
}

# Версия правил отбора. Поднимать при любой правке фильтра (сети, классы, пороги):
# кэш Streamlit не знает, что поменялся модуль, и без этого ещё 6 часов отдавал бы
# список по старым правилам — так Solana и осталась в витрине после её удаления.
SELECTION_VERSION = 2

# Порог TVL по классам. Общий порог в $10 млн отсекал бы золото и акции целиком:
# крупнейший пул с PAXG — $9,4 млн, с токенизированными акциями — $2,6 млн. То
# есть «блючип» по факту остаётся только BTC/ETH/стейблы, а остальное исчезает
# не потому, что плохое, а потому, что рынок по нему ещё маленький.
CLASS_FLOORS: dict[str, float] = {
    "default": 10_000_000.0,
    "HYPE": 5_000_000.0,
    "GOLD": 1_000_000.0,
    "STOCK": 1_000_000.0,
}


def classify(token: str) -> str | None:
    """Класс актива по тикеру: BTC, ETH, HYPE, GOLD, USDC… или None для прочего."""
    name = "".join(str(token).upper().split())
    if not name:
        return None
    for label, variants in CLASSES.items():
        if name in variants:
            return label
    if name in STOCK_BASES:
        return f"STOCK:{name}"
    for prefix in STOCK_PREFIXES:
        if name.startswith(prefix) and name[len(prefix):] in STOCK_BASES:
            return f"STOCK:{name[len(prefix):]}"
        for suffix in STOCK_SUFFIXES:
            if name == f"{prefix}{suffix}" or not name.startswith(prefix) \
                    or not name.endswith(suffix):
                continue
            core = name[len(prefix):len(name) - len(suffix)]
            if core in STOCK_BASES:
                return f"STOCK:{core}"
    for suffix in STOCK_SUFFIXES:
        if not name.endswith(suffix):
            continue
        core = name[:-len(suffix)]
        if core in STOCK_BASES:
            return f"STOCK:{core}"
    return None


def _norm_pool(pool: dict) -> dict:
    symbol = str(pool.get("symbol") or "")
    tokens = [s.strip() for s in symbol.replace("→", "-").replace("/", "-").split("-") if s.strip()]
    classes = [classify(t) for t in tokens]
    pair = None
    if len(tokens) == 2 and all(classes):
        pair = "–".join(sorted(str(c) for c in classes))
    return {
        **pool,
        "_symbol": symbol,
        "_tokens": tokens,
        "_classes": classes,
        "_pair": pair,
    }


def _floor_for(pool: dict, floors: dict[str, float], fallback: float) -> float:
    """Порог TVL для этого пула: у золота и акций он ниже, чем у BTC и ETH."""
    for cls in pool.get("_classes") or []:
        if not cls:
            continue
        key = "STOCK" if str(cls).startswith("STOCK:") else str(cls)
        if key in floors:
            return float(floors[key])
    return float(floors.get("default", fallback))


def is_blue_chip(pool: dict, *, min_tvl: float = 10_000_000.0,
                 floors: dict[str, float] | None = None) -> bool:
    """Пул годится в витрину: блючип-пара, крупная сеть, торговля и доход от комиссий.

    Флаг аномалии (`outlier`) не отсекаем, а тащим в вывод: у DefiLlama он стоит
    в том числе на пулах WETH/USDC, где APR выглядит подозрительно высоким, —
    то есть именно на тех, которые Сергей и хочет сравнить со своими. Выкинуть
    их значит спрятать ответ на его вопрос; показать без пометки — соврать.
    """
    if pool.get("chain") not in CHAINS:
        return False
    if (pool.get("tvlUsd") or 0) < _floor_for(pool, floors or CLASS_FLOORS, min_tvl):
        return False
    if len(pool.get("_tokens") or []) != 2 or not pool.get("_pair"):
        return False
    # Витрина про доход с комиссий: без данных о нём и без торговли строка пустая.
    if pool.get("apyBase") is None or (pool.get("volumeUsd1d") or 0) <= 0:
        return False
    return True


def _metric(pool: dict, sort_by: str) -> float:
    """Метрика ранжирования; пустое значение уходит в конец, а не роняет расчёт."""
    if sort_by == "volume":
        return float(pool.get("volumeUsd1d") or 0)
    value = pool.get(sort_by)
    return float(value) if value is not None else float("-inf")


def select(pools: list[dict], *, min_tvl: float = 10_000_000.0, limit: int = 10,
           sort_by: str = "apyBase", floors: dict[str, float] | None = None) -> list[dict]:
    """Витрина: по одному лучшему пулу на пару, затем ранжирование пар.

    Одна пара — один пул: иначе топ занимает одна и та же пара в разных тирах
    комиссии и на разных сетях, а остальные возможности не видно.
    """
    picked: dict[str, dict] = {}
    for pool in pools:
        row = _norm_pool(pool)
        if not is_blue_chip(row, min_tvl=min_tvl, floors=floors):
            continue
        best = picked.get(row["_pair"])
        if best is None or _metric(row, sort_by) > _metric(best, sort_by):
            picked[row["_pair"]] = row

    rows = sorted(picked.values(), key=lambda p: -_metric(p, sort_by))[:limit]
    out = []
    for p in rows:
        tier = f" · {p['poolMeta']}" if p.get("poolMeta") else ""
        # У пары одного класса (wstETH/ETH, PAXG/XAUT) подпись по классу вышла бы
        # «ETH–ETH» и «GOLD–GOLD»: там показываем конкретные тикеры.
        classes = [str(c) for c in (p.get("_classes") or [])]
        display = sorted(c.split(":")[-1] for c in classes)   # STOCK:NVDA → NVDA
        label = ("–".join(display) if len(set(classes)) > 1
                 else "–".join(sorted(t.upper() for t in p["_tokens"])))
        out.append({
            "pair": label,
            "instrument": f"{p['_symbol']}{tier}",
            "chain": p.get("chain"),
            "project": (p.get("project") or "?").replace("-", " "),
            "tvl": float(p.get("tvlUsd") or 0),
            "apy_base": float(p["apyBase"]) if p.get("apyBase") is not None else None,
            "apy_reward": float(p["apyReward"]) if p.get("apyReward") is not None else None,
            "apy_total": float(p["apy"]) if p.get("apy") is not None else None,
            "apy_mean30d": float(p["apyMean30d"]) if p.get("apyMean30d") is not None else None,
            "apy_base7d": float(p["apyBase7d"]) if p.get("apyBase7d") is not None else None,
            "il7d": float(p["il7d"]) if p.get("il7d") is not None else None,
            "volume_24h": float(p.get("volumeUsd1d") or 0),
            "stable": bool(p.get("stablecoin")),
            "flagged": bool(p.get("outlier")),
            "tier": p.get("poolMeta"),
            "pool_id": p.get("pool"),
            "url": f"https://defillama.com/yields/pool/{p.get('pool')}",
        })
    return out


def fetch_pools(timeout: int = 40, attempts: int = 3) -> list[dict]:
    """Список всех пулов DefiLlama. ~11 МБ, поэтому вызывать с кэшем на часы."""
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            req = urllib.request.Request(POOLS_URL, headers={
                "User-Agent": "defi-dashboard/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
            data = payload.get("data") if isinstance(payload, dict) else payload
            if not isinstance(data, list) or not data:
                raise RuntimeError("ответ без списка пулов")
            return data
        except Exception as exc:  # noqa: BLE001 — сеть тут штатно ненадёжна
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"DefiLlama недоступна: {type(last).__name__}: {last}")


def save_snapshot(rows: list[dict]) -> None:
    """Снимок витрины на диск: если сеть в облаке отвалится, блок не опустеет."""
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(
        json.dumps({"read_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                    "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8")


def load_snapshot(stale_ok: bool = True) -> dict:
    if not SNAPSHOT.exists():
        return {"rows": [], "read_at": None}
    try:
        data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"rows": [], "read_at": None}
    return {"rows": data.get("rows") or [], "read_at": data.get("read_at")}
