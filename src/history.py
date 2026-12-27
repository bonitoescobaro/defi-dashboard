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


def add_snapshot(
    day: str,
    total: float,
    deposits: float = 0.0,
    note: str = "",
    debt: float | None = None,
    adjustment: float | None = None,
) -> list[dict]:
    """Добавляет или обновляет снимок за дату (формат YYYY-MM-DD).

    debt — суммарный долг по займам на дату. Если он передан, в снимок пишется и
    собственный капитал (`net` = total − debt). Снимки до 27.12.2026 долга не знают
    и остаются только с total: переписывать прошлые цифры нельзя, иначе линия на
    графике покажет фальшивый обвал в момент смены учёта.

    Прочие поля существующего снимка (adjustment, debt, net) при повторной записи
    за ту же дату сохраняются — раньше правка базы терялась.
    """
    rows = load()
    old = next((r for r in rows if r["date"] == day), {})
    rows = [r for r in rows if r["date"] != day]

    row: dict = {"date": day, "total": float(total), "deposits": float(deposits), "note": note}
    if debt is not None:
        row["debt"] = float(debt)
        row["net"] = float(total) - float(debt)
    elif old.get("debt") is not None:
        row["debt"] = old["debt"]
        row["net"] = old.get("net", float(total) - float(old["debt"]))
    adj = adjustment if adjustment is not None else old.get("adjustment")
    if adj:
        row["adjustment"] = float(adj)

    rows.append(row)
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
    """Итоги: сколько всего, суммарная доходность, лучший и худший месяц.

    Кроме рыночной стоимости отдаёт собственный капитал (`net`) по последнему снимку,
    где долг известен. Снимки до 27.12.2026 записаны без долга, поэтому `net` может
    быть None — это отсутствие данных, а не ноль.
    """
    empty = {
        "total": 0.0,
        "cum_return_pct": 0.0,
        "deposits": 0.0,
        "best": None,
        "worst": None,
        "net": None,
        "net_debt": None,
        "net_date": None,
    }
    if not rows or not months:
        return empty
    rows_sorted = sorted(rows, key=lambda r: r["date"])
    first = rows_sorted[0]
    last = rows_sorted[-1]
    deposits = sum(r.get("deposits", 0.0) for r in rows)
    adjust = sum(r.get("adjustment", 0.0) for r in rows)
    cum = (
        (last["total"] - first["total"] - deposits - adjust) / first["total"] * 100
        if first["total"]
        else 0.0
    )
    best = max(months, key=lambda m: m["return_pct"])
    worst = min(months, key=lambda m: m["return_pct"])
    net_rows = [r for r in rows_sorted if r.get("net") is not None]
    last_net = net_rows[-1] if net_rows else None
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
        "net": last_net["net"] if last_net else None,
        "net_debt": last_net.get("debt") if last_net else None,
        "net_date": last_net["date"] if last_net else None,
    }