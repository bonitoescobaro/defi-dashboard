"""Копилка на отпуск: цель, балансы и прогресс.

Задача блока — показать движение: сколько накоплено, сколько осталось и когда
цель закроется при текущем темпе. Купоны и проценты сознательно не разносим по
месяцам: их вклад в дату цели — считанные дни.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "savings.json"


def load() -> dict:
    if not PATH.exists():
        return {"goal": 0, "monthly_plan": 0, "accounts": [], "history": []}
    return json.loads(PATH.read_text(encoding="utf-8"))


def save(data: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def total(data: dict) -> float:
    return float(sum(float(a.get("amount", 0)) for a in data.get("accounts", [])))


def average_contribution(data: dict) -> float:
    """Средний фактический взнос по истории; если истории мало — плановый."""
    rows = sorted(data.get("history", []), key=lambda r: r["date"])
    paid = [float(r.get("contribution", 0)) for r in rows if float(r.get("contribution", 0)) > 0]
    if len(paid) >= 2:
        return sum(paid) / len(paid)
    return float(data.get("monthly_plan", 0))


def add_snapshot(day: str, accounts_total: float, contribution: float = 0.0) -> dict:
    """Записывает баланс на дату и при необходимости — взнос за период."""
    data = load()
    rows = [r for r in data.get("history", []) if r["date"] != day]
    rows.append({"date": day, "total": float(accounts_total), "contribution": float(contribution)})
    data["history"] = sorted(rows, key=lambda r: r["date"])
    save(data)
    return data


def progress(data: dict, today: date | None = None) -> dict:
    """Прогресс к цели: остаток, темп и ожидаемая дата закрытия."""
    today = today or date.today()
    saved = total(data)
    goal = float(data.get("goal", 0) or 0)
    remaining = max(goal - saved, 0.0)
    monthly = average_contribution(data)
    months = remaining / monthly if monthly > 0 else None
    eta = None
    if months is not None:
        # прибавляем месяцы приблизительно: 30.44 дня — средняя длина месяца
        eta = today + timedelta(days=months * 30.44)
    return {
        "saved": saved,
        "goal": goal,
        "remaining": remaining,
        "share": (saved / goal * 100) if goal else 0.0,
        "monthly": monthly,
        "months": months,
        "eta": eta,
        "history": sorted(data.get("history", []), key=lambda r: r["date"]),
    }