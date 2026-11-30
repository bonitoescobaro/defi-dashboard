"""Журнал взносов и выводов по токенам.

Нужен, чтобы отделять «я купил» от «рынок вырос»: без него любая докупка
попадает в вклад актива как рост.
"""

from __future__ import annotations

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "flows.json"


def load() -> list[dict]:
    if not PATH.exists():
        return []
    data = json.loads(PATH.read_text(encoding="utf-8"))
    rows = data.get("flows") or []
    return sorted(rows, key=lambda r: r["date"])


def save(rows: list[dict]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(
        json.dumps({"flows": sorted(rows, key=lambda r: r["date"])},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def add(day: str, token: str, qty: float, usd: float, kind: str = "buy") -> list[dict]:
    """Добавляет операцию: kind = buy (внёс) | sell (вывел)."""
    rows = load()
    rows.append(
        {"date": day, "token": token.upper(), "qty": float(qty),
         "usd": float(usd), "kind": kind}
    )
    save(rows)
    return sorted(rows, key=lambda r: r["date"])


def net_qty(rows: list[dict], token: str, after: str) -> float:
    """Сколько токена добавлено операциями позже указанной даты."""
    total = 0.0
    for row in rows:
        if row["token"] != token.upper() or row["date"] <= after:
            continue
        sign = 1 if row.get("kind", "buy") == "buy" else -1
        total += sign * float(row["qty"])
    return total


def net_usd(rows: list[dict], token: str, after: str) -> float:
    """Сколько денег внесено (минус выведено) в этот токен после даты."""
    total = 0.0
    for row in rows:
        if row["token"] != token.upper() or row["date"] <= after:
            continue
        sign = 1 if row.get("kind", "buy") == "buy" else -1
        total += sign * float(row["usd"])
    return total