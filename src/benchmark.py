"""Бенчмарк: с чем сравнивать портфель.

Считаем, что было бы, если бы в дату первого снимка те же деньги вложили в:
- BTC (просто холд),
- портфель 50/50 BTC + ETH,
- стейблкоины (по заданной ставке, по умолчанию 0%).

Все ряды нормируются к 100 на старте, поэтому видно, кто обогнал.
Исторические цены — CoinMarketCap (v2 quotes/historical).
"""

from __future__ import annotations

from datetime import date

import requests

from .env import get

CMC_HIST = "https://pro-api.coinmarketcap.com/v2/cryptocurrency/quotes/historical"


def daily_closes(ids: tuple[int, ...], start: str, end: str, attempts: int = 3) -> dict:
    """{id: {'YYYY-MM-DD': цена}} за период (start/end — ISO-строки)."""
    key = get("CMC_API_KEY")
    if not key:
        raise RuntimeError("Не задан CMC_API_KEY")

    payload = None
    last_error = ""
    for _ in range(attempts):
        try:
            resp = requests.get(
                CMC_HIST,
                params={
                    "id": ",".join(str(i) for i in ids),
                    "time_start": start,
                    "time_end": end,
                    "interval": "1d",
                    "convert": "USD",
                },
                headers={"X-CMC_PRO_API_KEY": key, "Accept": "application/json"},
                timeout=30,
            )
            resp.raise_for_status()
            payload = resp.json()
            break
        except Exception as exc:
            last_error = str(exc)

    if payload is None:
        raise RuntimeError(f"CoinMarketCap: {last_error}")

    out: dict[int, dict[str, float]] = {}
    data = payload.get("data") or {}
    # форма ответа зависит от числа запрошенных монет: бывает dict по id, бывает список
    items = data.values() if isinstance(data, dict) else data
    for item in items:
        if not isinstance(item, dict) or "id" not in item:
            continue
        series: dict[str, float] = {}
        for point in item.get("quotes") or []:
            stamp = str(point.get("timestamp", ""))[:10]
            price = ((point.get("quote") or {}).get("USD") or {}).get("price")
            if stamp and price:
                series[stamp] = float(price)
        out[int(item["id"])] = dict(sorted(series.items()))
    return out


def _price_at(series: dict[str, float], day: str) -> float | None:
    """Цена на дату или ближайшая предыдущая."""
    if not series:
        return None
    if day in series:
        return series[day]
    earlier = [d for d in series if d <= day]
    return series[max(earlier)] if earlier else min(series.values(), key=lambda _: 0) or None


def build_series(
    rows: list[dict],
    closes: dict[int, dict[str, float]],
    stable_apr: float = 0.0,
) -> list[dict]:
    """Ряды «портфель / BTC / 50-50 / стейблы», нормированные к 100 на старте."""
    if len(rows) < 2:
        return []

    btc = closes.get(1, {})
    eth = closes.get(1027, {})
    base_total = float(rows[0]["total"])
    base_day = rows[0]["date"]
    btc0 = _price_at(btc, base_day)
    eth0 = _price_at(eth, base_day)
    start = date.fromisoformat(base_day)

    out: list[dict] = []
    for row in rows:
        day = row["date"]
        days = (date.fromisoformat(day) - start).days
        btc_now = _price_at(btc, day)
        eth_now = _price_at(eth, day)

        btc_value = base_total * (btc_now / btc0) if btc_now and btc0 else base_total
        if btc_now and eth_now and btc0 and eth0:
            mix_value = base_total * 0.5 * (btc_now / btc0 + eth_now / eth0)
        else:
            mix_value = base_total
        stable_value = base_total * (1 + stable_apr / 100) ** (days / 365)

        out.append(
            {
                "date": day,
                "portfolio": float(row["total"]) / base_total * 100,
                "btc": btc_value / base_total * 100,
                "mix": mix_value / base_total * 100,
                "stables": stable_value / base_total * 100,
                "portfolio_usd": float(row["total"]),
                "btc_usd": btc_value,
                "mix_usd": mix_value,
                "stables_usd": stable_value,
                "days": days,
            }
        )
    return out