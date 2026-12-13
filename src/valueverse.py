"""Valueverse API — скринер доходности холдерам и расчёты P/FCFt по окнам.

P/FCFt = база капитала / годовой поток. Поток — не дивиденд всем держателям:
это либо грубое финансирование, либо косвенный захват стоимости (комиссии,
байбэки, выкуп с рынка). Поэтому рядом с каждым числом едет подпись сценария
(какой именно поток считается) и его условие.

Как устроен API (проверено 13.12.2026):
- ``GET /v1/screener?window=30d`` — все опубликованные токены одним ранкингом;
  у каждой строки уже выбрана «ранжирующая» трактовка (``calculation.id`` =
  ``max``) и лежат ссылки ``links.details``.
- ``GET /v1/tokens/{slug}?include=valuations`` — карточка токена: цена, список
  сценариев (``valuations``) и все метрики (``metrics``). Значения сценария
  приходят НЕ цифрами, а ссылками ``{"metric_id": "valuation.max.p_fcf.30d"}`` —
  число надо достать из ``metrics``. Так сделано, чтобы одна метрика
  переиспользовалась всеми сценариями.
- Поток в окне — трейлинг-сумма за окно, поэтому годовой = поток × 365 / дней
  окна (для ``annualized`` множитель 1). Проверено: база / годовой поток
  сходится с ``p_fcf`` из API до второго знака.
- Токены в статусе roadmap (``category=roadmap``) расчёта не имеют: у них пустой
  ``valuations`` и ``coverage.valuation=not_available``. Такие строки показываем
  без чисел, а не прячем — так понятно, что токен вообще на радаре.

Кэш: дашборд читает data/valuations.json (файл коммитится), в облаке ключа нет.
Локально файл обновляется командой ``python scripts/refresh_valuations.py``
или кнопкой «Обновить» прямо в дашборде.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .env import get

API = "https://api.valueverse.ai/v1"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36"

PATH = Path(__file__).resolve().parent.parent / "data" / "valuations.json"

# Окна, в которых Valueverse публикует поток. Порядок — от короткого к длинному,
# annualized последним: это отдельная трактовка (365d трейлинг), а не «среднее».
WINDOWS: tuple[str, ...] = ("7d", "30d", "90d", "180d", "365d", "annualized")
WINDOW_LABELS: dict[str, str] = {
    "7d": "7 дн",
    "30d": "30 дн",
    "90d": "90 дн",
    "180d": "180 дн",
    "365d": "365 дн",
    "annualized": "годовой",
}
WINDOW_DAYS: dict[str, int] = {"7d": 7, "30d": 30, "90d": 90, "180d": 180, "365d": 365, "annualized": 365}

# Токены раздела — ровно те, что были в разборе Valueverse, в порядке ранкинга.
# roadmap-токены идут в конце: у них нет расчёта, но они на радаре проекта.
TOKENS: tuple[dict[str, str], ...] = (
    {"slug": "hydx", "symbol": "HYDX", "name": "HYDX"},
    {"slug": "nest", "symbol": "NEST", "name": "NEST"},
    {"slug": "fxn", "symbol": "FXN", "name": "FXN"},
    {"slug": "aero", "symbol": "AERO", "name": "Aerodrome Finance"},
    {"slug": "ram", "symbol": "RAM", "name": "Ramses"},
    {"slug": "aerostrat", "symbol": "AEROSTRAT", "name": "Aerostrat"},
    {"slug": "yb", "symbol": "YB", "name": "Yield Basis"},
    {"slug": "gomining", "symbol": "GOMINING", "name": "Gomining"},
    {"slug": "crv", "symbol": "CRV", "name": "Curve DAO"},
    {"slug": "pump", "symbol": "PUMP", "name": "Pump.fun"},
    {"slug": "pendle", "symbol": "PENDLE", "name": "Pendle"},
    {"slug": "sdt", "symbol": "SDT", "name": "Stake DAO"},
    {"slug": "up", "symbol": "UP", "name": "up."},
    {"slug": "sky", "symbol": "SKY", "name": "SKY"},
    {"slug": "geod", "symbol": "GEOD", "name": "GEODNET"},
    {"slug": "pons", "symbol": "PONS", "name": "Pons"},
    {"slug": "rail", "symbol": "RAIL", "name": "Railgun"},
    {"slug": "lit", "symbol": "LIT", "name": "Lighter"},
    {"slug": "cake", "symbol": "CAKE", "name": "PancakeSwap"},
    {"slug": "uni", "symbol": "UNI", "name": "Uniswap"},
    {"slug": "drv", "symbol": "DRV", "name": "Derive"},
    {"slug": "hype", "symbol": "HYPE", "name": "Hyperliquid"},
    {"slug": "ethfi", "symbol": "ETHFI", "name": "Ether.fi"},
    {"slug": "link", "symbol": "LINK", "name": "Chainlink"},
    {"slug": "bron", "symbol": "BRON", "name": "Bron"},
    {"slug": "aave", "symbol": "AAVE", "name": "Aave"},
    {"slug": "chip", "symbol": "CHIP", "name": "USD.AI"},
    {"slug": "clanker", "symbol": "CLANKER", "name": "Clanker"},
    {"slug": "velo", "symbol": "VELO", "name": "Velodrome Finance"},
    {"slug": "bnkr", "symbol": "BNKR", "name": "BankrCoin"},
    {"slug": "cow", "symbol": "COW", "name": "CoW Protocol"},
    {"slug": "diem", "symbol": "DIEM", "name": "DIEM"},
    {"slug": "gno", "symbol": "GNO", "name": "Gnosis"},
    {"slug": "syrup", "symbol": "SYRUP", "name": "Maple Finance"},
    {"slug": "vvv", "symbol": "VVV", "name": "Venice Token"},
    {"slug": "wallet", "symbol": "WALLET", "name": "Ambire Wallet"},
    {"slug": "well", "symbol": "WELL", "name": "Moonwell"},
)


# ------------------------------------------------------------------ запросы
def api_key() -> str:
    return get("VALUEVERSE_API_KEY")


def _call(path: str, params: dict | None = None, *, tries: int = 3, timeout: int = 40) -> dict:
    """GET к Valueverse с ретраями: сеть на этом хосте нестабильна, бывают 429/5xx."""
    key = api_key()
    if not key:
        raise RuntimeError("Нет VALUEVERSE_API_KEY: добавь ключ в .env")
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)

    last: Exception | None = None
    for attempt in range(tries):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "Authorization": "Bearer " + key,
                    "accept": "application/json",
                    "User-Agent": UA,
                },
            )
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:200]
            last = RuntimeError(f"HTTP {exc.code} на {path}: {body}")
            if exc.code in (401, 404):
                break  # ключ или адрес — повторять бессмысленно
        except Exception as exc:  # таймауты, обрывы TLS
            last = exc
        if attempt < tries - 1:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Valueverse не ответил ({path}): {last}")


def screener(window: str = "30d") -> dict:
    """Ранкинг всех опубликованных токенов за окно."""
    return _call("/screener", {"window": window})


def token_detail(slug: str) -> dict:
    """Карточка токена: цена, сценарии, метрики."""
    return _call(f"/tokens/{slug}", {"include": "valuations"})


# ------------------------------------------------------------------ разбор
def _metric(metrics: dict, ref: dict | None) -> dict | None:
    """Ссылка на метрику → её последнее значение.

    Сценарий отдаёт не числа, а ``{"metric_id": "..."}``; сами числа лежат в
    ``data.metrics``. Пустая ссылка (у части окон потока нет) — это None, а не 0:
    ноль здесь означал бы «поток есть, и он нулевой».
    """
    if not ref:
        return None
    metric = metrics.get(ref.get("metric_id") or "") or {}
    latest = metric.get("latest") or {}
    if latest.get("state") not in (None, "available") or latest.get("value") in (None, ""):
        return None
    try:
        value = float(latest["value"])
    except (TypeError, ValueError):
        return None
    return {
        "value": value,
        "date": latest.get("date"),
        "label": metric.get("label") or ref.get("metric_id"),
        "metric_id": metric.get("id") or ref.get("metric_id"),
        "unit": (metric.get("unit") or {}).get("kind"),
    }


def annualized(flow: float | None, window: str) -> float | None:
    """Поток за окно → годовой. Годовое окно уже нормировано, множитель 1."""
    if flow is None:
        return None
    days = WINDOW_DAYS.get(window, 365)
    return flow * 365 / days


def parse_token(payload: dict) -> dict:
    """Ответ /tokens/{slug} → строка для таблицы и карточки."""
    data = payload.get("data") or {}
    metrics = data.get("metrics") or {}
    scenarios = {s.get("id"): s for s in data.get("valuations") or []}
    ranked = data.get("ranked_valuation_id")
    scenario = scenarios.get(ranked) or (next(iter(scenarios.values())) if scenarios else None)

    row: dict = {
        "slug": data.get("slug"),
        "symbol": data.get("symbol"),
        "name": data.get("name"),
        "category": data.get("category"),
        "tokenomics": data.get("tokenomics"),
        "url": data.get("url"),
        "price": None,
        "metric_count": data.get("metric_count"),
        "scenario_id": scenario.get("id") if scenario else None,
        "scenario_label": scenario.get("label") if scenario else None,
        "scenario_note": (scenario.get("eligibility") if scenario else None),
        "scenario_description": (scenario.get("description") if scenario else None),
        "base": None,
        "capital_label": None,
        "windows": {},
    }

    quote = data.get("quote") or {}
    try:
        row["price"] = float(quote["value"]) if quote.get("value") not in (None, "") else None
    except (TypeError, ValueError):
        row["price"] = None

    if not scenario or not data.get("valuations"):
        row["status"] = "roadmap" if data.get("category") == "roadmap" else "нет расчёта"
        return row

    base = _metric(metrics, scenario.get("capital_base"))
    if base:
        row["base"] = base["value"]
        row["capital_label"] = base["label"]

    p_fcf_refs = scenario.get("p_fcf") or {}
    flow_refs = scenario.get("cashflow") or {}
    for window in WINDOWS:
        flow = _metric(metrics, flow_refs.get(window))
        multiple = _metric(metrics, p_fcf_refs.get(window))
        row["windows"][window] = {
            "p_fcf": multiple["value"] if multiple else None,
            "flow": flow["value"] if flow else None,
            "flow_label": flow["label"] if flow else None,
            "annualized": annualized(flow["value"] if flow else None, window),
            "date": (multiple or flow or {}).get("date"),
        }
    row["status"] = "ok"
    return row


RANKED_CATEGORIES: tuple[str, ...] = ("core", "extended", "frontier")


def _rank_rows(rows: list[dict], window: str = "30d") -> list[dict]:
    """Проставить места в окне: только внутри ранкинга Valueverse, по возрастанию.

    В ранкинг попадают опубликованные токены с расчётом (core / extended /
    frontier). Roadmap-токены расчёта не имеют, а устаревшие (VELO) не помечены
    категорией — их Valueverse из ранкинга исключает, значит и мы не ставим
    им место, иначе нумерация разъедется с сайтом.
    """
    ranked = [
        r
        for r in rows
        if r.get("category") in RANKED_CATEGORIES
        and (r["windows"].get(window) or {}).get("p_fcf") is not None
    ]
    ranked.sort(key=lambda r: r["windows"][window]["p_fcf"])
    for row in rows:
        row["rank"] = None
    for place, row in enumerate(ranked, start=1):
        row["rank"] = place
    return rows


def snapshot(slugs: tuple[str, ...] | None = None, window: str = "30d") -> dict:
    """Снять все токены раздела: скринер одним файлом, детали — по токену."""
    wanted = slugs or tuple(t["slug"] for t in TOKENS)
    known = {t["slug"]: t for t in TOKENS}

    rows: list[dict] = []
    errors: list[str] = []
    as_of: str | None = None

    for slug in wanted:
        try:
            payload = token_detail(slug)
        except Exception as exc:
            errors.append(f"{slug}: {exc}")
            continue
        try:
            row = parse_token(payload)
        except Exception as exc:  # разбор не должен ронять весь снимок
            errors.append(f"{slug}: разбор не удался ({exc})")
            continue
        row.update({k: v for k, v in (known.get(slug) or {}).items() if k != "slug" and v})
        row["as_of"] = (payload.get("meta") or {}).get("as_of")
        as_of = row["as_of"] or as_of
        rows.append(row)

    result = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "valueverse",
        "window": window,
        "windows": list(WINDOWS),
        "as_of": as_of,
        "rows": _rank_rows(rows, window),
        "errors": errors,
    }
    return result


# ------------------------------------------------------------------ файл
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
    stamp = load().get("updated_at")
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() / 3600
