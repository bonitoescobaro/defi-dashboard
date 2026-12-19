"""Цели Сергея: их две, и живут они в разных единицах.

Отпуск — рублёвая копилка на отдельном счёте, прогресс задают взносы (считает
`src/savings.py`). Портфель — доллары: цель по рыночной стоимости, и цифру даёт
раздел «Портфель», поэтому своего хранилища у неё нет — только константа
`PORTFOLIO_GOAL` в config.py.

Смысл модуля — одна формула прогресса на два места (дашборд и месячный отчёт).
Продублируй её в скрипте, и однажды «85,5%» в дашборде разойдётся с «84%» в
отчёте, потому что в одном месте цель брали из файла, а в другом из константы.
"""

from __future__ import annotations

from src.config import PORTFOLIO_GOAL


def money_usd(value: float) -> str:
    """«$5 043» — пробел как разделитель тысяч читается лучше запятой."""
    return f"${value:,.0f}".replace(",", " ")


def portfolio_progress(total: float | None, goal: float | None = None) -> dict:
    """Прогресс к цели по портфелю: текущая стоимость, остаток и доля.

    Доля считается от рыночной стоимости — ровно того числа, что показывает
    раздел «Портфель». Долг Aave здесь не вычитается: иначе цель и раздел
    показывали бы разные стоимости одного и того же портфеля.
    """
    target = float(goal if goal is not None else (PORTFOLIO_GOAL or 0))
    current = float(total or 0)
    return {
        "title": f"Портфель — {money_usd(target)}",
        "current": current,
        "goal": target,
        "remaining": max(target - current, 0.0),
        "share": (current / target * 100) if target else 0.0,
        "reached": bool(target) and current >= target,
    }
