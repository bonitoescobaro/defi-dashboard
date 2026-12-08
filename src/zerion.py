"""Он-чейн балансы и позиции из Zerion API.

Зачем: количества токенов в config.py собираются руками по снимкам CMC и
расходятся с реальностью (не видны wstETH, veAERO, LP и вторая залоговая
позиция). Zerion отдаёт нормализованный список позиций по адресам:
кошельковые токены, депозиты в протоколах, займы, залоченное и стейки.

Что делает этот модуль:
1. тянет /positions по всем адресам (simple + complex);
2. склеивает дубликаты: aToken-расписка в кошельке и депозит в протоколе —
   это одна и та же позиция, считаем один раз;
3. раскладывает по группам-«семьям» (wstETH + WETH + ETH = ETH, cvxCRV +
   sdCRV + CRV = CRV и так далее) и отдельно собирает займы;
4. кладёт результат в data/balances.json — дашборд читает файл и не ходит
   в интернет на каждый рендер.

Zerion отдаёт стоимость в USD, поэтому количество «эквивалента» считается в
data.py по цене CMC: qty = usd / price. Так wstETH попадает в ETH-позицию по
своей стоимости, а не по формальному числу монет.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .config import EXCLUDED_PROTOCOLS
from .env import get

API = "https://api.zerion.io/v1"
# Cloudflare у Zerion отбивает запросы с User-Agent от Python (ошибка 1010),
# поэтому притворяемся браузером.
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"

PATH = Path(__file__).resolve().parent.parent / "data" / "balances.json"

# Группы-семьи: производные одного и того же актива складываем вместе.
GROUPS: dict[str, tuple[str, ...]] = {
    "ETH": ("ETH", "WETH", "wstETH", "rETH", "cbETH"),
    "BTC": ("BTC", "WBTC", "cbBTC", "tBTC"),
    "CRV": ("CRV", "cvxCRV", "sdCRV", "asdCRV", "st-yCRV"),
    "HYPE": ("HYPE", "WHYPE", "kHYPE"),
    "CVX": ("CVX",),
    "AERO": ("AERO",),
    "LDO": ("LDO",),
    "ARB": ("ARB",),
    "ZK": ("ZK",),
    "W": ("W",),
    "PONS": ("PONS",),
    "INDEX": ("Index", "INDEX"),
    "PYTH": ("PYTH",),
    "JUP": ("JUP",),
    "APT": ("APT",),
    "STRK": ("STRK",),
    "PEPE": ("PEPE",),
    "DEGEN": ("DEGEN",),
    "USDT": ("USDT", "USDT0", "USD₮0"),
    "USDC": ("USDC", "USDC.e"),
}

# Приставки aToken-расписок Aave: aEthWETH, aArbARB, aBasUSDC и т.п.
_RECEIPT_PREFIXES = ("aeth", "aarb", "abas", "aopt", "apol", "aava", "agho", "agno", "ascr", "abnb")

_KIND_BY_TYPE = {
    "wallet": "wallet",
    "deposit": "deposit",
    "loan": "loan",
    "locked": "locked",
    "staked": "staked",
    "reward": "reward",
    "investment": "wallet",
}


def _auth() -> str:
    key = get("ZERION_API_KEY")
    if not key:
        raise RuntimeError("Нет ZERION_API_KEY: добавь ключ в .env")
    return "Basic " + base64.b64encode(f"{key}:".encode()).decode()


def _call(path: str, tries: int = 4, timeout: int = 35) -> dict:
    """GET к Zerion с ретраями: сеть на этом хосте нестабильна, плюс бывают 429/5xx."""
    last: str = "нет попыток"
    for attempt in range(tries):
        req = urllib.request.Request(
            API + path,
            headers={"accept": "application/json", "authorization": _auth(), "User-Agent": UA},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}: {exc.read().decode()[:120]}"
            if exc.code in (429, 500, 502, 503, 520, 524) and attempt < tries - 1:
                time.sleep(2 + attempt * 2)
                continue
            break
        except Exception as exc:  # таймаут, обрыв соединения
            last = str(exc)[:160]
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
                continue
            break
    raise RuntimeError(f"Zerion недоступен: {last}")


def _normalize(symbol: str) -> str:
    """aEthWETH → WETH: расписка и депозит — одна позиция."""
    low = symbol.lower()
    for prefix in _RECEIPT_PREFIXES:
        if low.startswith(prefix) and len(symbol) > len(prefix):
            return symbol[len(prefix):]
    return symbol


def is_receipt(symbol: str) -> bool:
    low = symbol.lower()
    return any(low.startswith(p) for p in _RECEIPT_PREFIXES) and len(symbol) > 4


def _position_rows(address: str) -> list[dict]:
    """Плоский список позиций адреса из Zerion."""
    out: list[dict] = []
    for filt in ("only_simple", "only_complex"):
        payload = _call(f"/wallets/{address}/positions/?filter[positions]={filt}&currency=usd&size=200")
        for item in payload.get("data") or []:
            at = item.get("attributes") or {}
            fi = at.get("fungible_info") or {}
            protocol = at.get("protocol") or {}
            chain = ((item.get("relationships") or {}).get("chain") or {}).get("data") or {}
            out.append(
                {
                    "symbol": (fi.get("symbol") or at.get("name") or "?").strip(),
                    "name": fi.get("name") or "",
                    "qty": float((at.get("quantity") or {}).get("float") or 0.0),
                    "usd": float(at.get("value") or 0.0),
                    "protocol": (protocol.get("name") if isinstance(protocol, dict) else protocol) or "кошелёк",
                    "chain": chain.get("id") or "",
                    "kind": _KIND_BY_TYPE.get(str(at.get("position_type") or ""), "wallet"),
                    "address": address,
                }
            )
    return out


def _dedupe(rows: list[dict]) -> list[dict]:
    """Убирает двойной счёт: aToken-расписка + депозит в том же протоколе.

    Если рядом есть «настоящая» позиция того же актива с близкой стоимостью
    (±5%), расписку выбрасываем. Иначе обе остаются (это разные позиции).
    """
    by_symbol: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_symbol[_normalize(row["symbol"]).lower()].append(row)

    kept: list[dict] = []
    for _, group in by_symbol.items():
        receipts = [r for r in group if is_receipt(r["symbol"])]
        plain = [r for r in group if not is_receipt(r["symbol"])]
        drop: set[int] = set()
        for receipt in receipts:
            for other in plain:
                if other["usd"] > 0 and abs(receipt["usd"] - other["usd"]) <= max(1.0, other["usd"] * 0.05):
                    drop.add(id(receipt))
                    break
        kept.extend(r for r in group if id(r) not in drop)
    return kept


def is_excluded(protocol: str) -> bool:
    """Протокол из чёрного списка: его позиции в нетто-портфель не идут."""
    low = str(protocol or "").lower()
    return any(marker in low for marker in EXCLUDED_PROTOCOLS)


def snapshot(addresses: list[str], extra_min_usd: float = 15.0) -> dict:
    """Собирает срез: группы-семьи, займы, внеконфиговые позиции и чистый итог."""
    rows: list[dict] = []
    net_worth = 0.0
    errors: list[str] = []
    excluded: list[dict] = []

    for address in addresses:
        try:
            rows.extend(_position_rows(address))
        except Exception as exc:
            errors.append(f"{address[:10]}: {exc}")

    clean = _dedupe(rows)

    # Позиции исключённых протоколов (GMX и т.п.) — в сторону, с пометкой.
    kept: list[dict] = []
    for row in clean:
        if is_excluded(row["protocol"]):
            excluded.append(row)
        else:
            kept.append(row)
    clean = kept

    group_usd: dict[str, float] = defaultdict(float)
    group_items: dict[str, list[dict]] = defaultdict(list)
    loans: list[dict] = []
    locks: list[dict] = []
    known_symbols = {s.lower() for symbols in GROUPS.values() for s in symbols}
    extras: dict[tuple[str, str], dict] = {}

    for row in clean:
        symbol = row["symbol"]
        if row["kind"] == "loan":
            loans.append(row)
            continue

        family = next((g for g, symbols in GROUPS.items() if symbol in symbols), None)
        if family:
            group_usd[family] += row["usd"]
            group_items[family].append(row)
            if row["kind"] in ("locked", "staked"):
                locks.append(row)
            continue

        if symbol.lower() in known_symbols:
            continue

        if row["usd"] >= extra_min_usd:
            key = (symbol, row["protocol"])
            slot = extras.setdefault(key, {**row, "usd": 0.0, "qty": 0.0})
            slot["usd"] += row["usd"]
            slot["qty"] += row["qty"]

    for family, usd in group_usd.items():
        net_worth += usd
    for extra in extras.values():
        net_worth += extra["usd"]
    for loan in loans:
        net_worth -= loan["usd"]

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "zerion",
        "addresses": list(addresses),
        "net_worth": round(net_worth, 2),
        "groups": {
            family: {"usd": round(usd, 2), "items": group_items[family]}
            for family, usd in sorted(group_usd.items(), key=lambda x: -x[1])
        },
        "loans": loans,
        "locks": locks,
        "extras": sorted(extras.values(), key=lambda r: -r["usd"]),
        "excluded": sorted(excluded, key=lambda r: -r["usd"]),
        "errors": errors,
        "positions_seen": len(clean),
    }


def save(data: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load() -> dict:
    if not PATH.exists():
        return {}
    try:
        return json.loads(PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def age_hours() -> float | None:
    data = load()
    stamp = data.get("updated_at")
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() / 3600
