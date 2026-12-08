"""История стоимости портфеля и месячные отчёты.

Логика отчёта как у фонда:
    доходность месяца = (стоимость в конце − стоимость в начале − взносы за месяц) / стоимость в начале

Без вычета взносов любая покупка выглядела бы «ростом», поэтому deposits хранятся
отдельно от рыночного результата.
"""

from __future__ import annotations

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "history.json"


def load() -> list[dict]:
    """Снимки из data/history.json, отсортированные по дате."""
    if not PATH.exists():
        return []
    data = json.loads(PATH.read_text(encoding="utf-8"))
    rows = data.get("snapshots") or []
    return sorted(rows, key=lambda r: r["date"])


def save(rows: list[dict]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {"snapshots": sorted(rows, key=lambda r: r["date"])}
    PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def add_snapshot(day: str, total: float, deposits: float = 0.0, note: str = "") -> list[dict]:
    """Добавляет или обновляет снимок за дату (формат YYYY-MM-DD)."""
    rows = [r for r in load() if r["date"] != day]
    rows.append({"date": day, "total": float(total), "deposits": float(deposits), "note": note})
    save(rows)
    return sorted(rows, key=lambda r: r["date"])


def monthly_report(rows: list[dict]) -> list[dict]:
    """Доходность по месяцам: (конец − начало − взносы − корректировки) / начало.

    adjustment — разовая правка базы учёта (например, когда в портфель впервые
    попали позиции, которых раньше не было в учёте: wstETH, veAERO, LP). Без
    вычета такой правки месяц показал бы фальшивый рост.
    """
    by_month: dict[str, list[dict]] = {}
    for row in rows:
        by_month.setdefault(row["date"][:7], []).append(row)

    out: list[dict] = []
    for month in sorted(by_month):
        items = sorted(by_month[month], key=lambda r: r["date"])
        start = items[0]["total"]
        end = items[-1]["total"]
        deposits = sum(r.get("deposits", 0.0) for r in items)
        adjust = sum(r.get("adjustment", 0.0) for r in items)
        ret = (end - start - deposits - adjust) / start * 100 if start else 0.0
        out.append(
            {
                "month": month,
                "start": start,
                "end": end,
                "deposits": deposits,
                "adjustment": adjust,
                "return_pct": ret,
                "growth_usd": end - start - deposits - adjust,
                "points": len(items),
            }
        )
    return out


def summary(rows: list[dict], months: list[dict]) -> dict:
    """Итоги: сколько всего, суммарная доходность, лучший и худший месяц."""
    if not rows or not months:
        return {"total": 0.0, "cum_return_pct": 0.0, "deposits": 0.0, "best": None, "worst": None}
    first = sorted(rows, key=lambda r: r["date"])[0]
    last = sorted(rows, key=lambda r: r["date"])[-1]
    deposits = sum(r.get("deposits", 0.0) for r in rows)
    adjust = sum(r.get("adjustment", 0.0) for r in rows)
    cum = (
        (last["total"] - first["total"] - deposits - adjust) / first["total"] * 100
        if first["total"]
        else 0.0
    )
    best = max(months, key=lambda m: m["return_pct"])
    worst = min(months, key=lambda m: m["return_pct"])
    return {
        "total": last["total"],
        "start": first["total"],
        "start_date": first["date"],
        "end_date": last["date"],
        "deposits": deposits,
        "cum_return_pct": cum,
        "growth_usd": last["total"] - first["total"] - deposits,
        "best": best,
        "worst": worst,
    }