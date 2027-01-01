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

import datetime as dt

from src.config import PORTFOLIO_GOAL, PORTFOLIO_MONTHLY, PORTFOLIO_ETA_RATES

MONTHS_RU = ("январь", "февраль", "март", "апрель", "май", "июнь",
             "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")

# Предел перебора: 50 лет. Срок больше — значит цель взносами не берётся вовсе,
# и честнее сказать это, чем показать дату в 2090 году.
_ETA_LIMIT = 600


def month_label(months: int, start: dt.date) -> str:
    """«август 2028» — месяц через N месячных взносов от старта."""
    total = start.month - 1 + months
    return f"{MONTHS_RU[total % 12]} {start.year + total // 12}"


def portfolio_eta(current: float | None, goal: float | None = None,
                  monthly: float | None = None,
                  rates: tuple[float, ...] | None = None,
                  start: dt.date | None = None) -> list[dict]:
    """Сколько идти до цели при взносе и разных доходностях.

    Считаем по-месячно, взнос — в начале месяца, доход — за месяц на всю сумму.
    Взносы берём из бюджета Сергея (не продажа портфеля), поэтому доходность
    задаётся сценарием: «только взносы» (0%) — это не сценарий, а жёсткий пол,
    который не зависит ни от рынка, ни от позиций; остальные — оценки.
    """
    target = float(goal if goal is not None else (PORTFOLIO_GOAL or 0))
    value = float(current or 0)
    step = float(PORTFOLIO_MONTHLY if monthly is None else monthly)
    today = start or dt.date.today()
    out: list[dict] = []
    for rate in (rates if rates is not None else PORTFOLIO_ETA_RATES):
        if value >= target and target:
            out.append({"rate": rate, "months": 0, "when": today,
                        "label": "цель уже достигнута", "reached": True})
            continue
        v, n, monthly_rate = value, 0, rate / 12.0
        while v < target and n < _ETA_LIMIT:
            v = (v + step) * (1 + monthly_rate)
            n += 1
        if v < target:
            out.append({"rate": rate, "months": None, "when": None,
                        "label": "взносами такого размера не достигается",
                        "reached": False})
            continue
        total = today.month - 1 + n
        when = dt.date(today.year + total // 12, total % 12 + 1, 1)
        out.append({"rate": rate, "months": n, "when": when, "value": v,
                    "label": month_label(n, today), "reached": True})
    return out


def money_usd(value: float) -> str:
    """«$5 043» — пробел как разделитель тысяч читается лучше запятой."""
    return f"${value:,.0f}".replace(",", " ")


def rate_label(rate: float) -> str:
    """Как называть сценарий в интерфейсе. Ноль — не сценарий, а пол."""
    if not rate:
        return "только взносы"
    return f"с рынком {rate * 100:.0f}% в год"


def eta_line(current: float | None, monthly: float | None = None,
             start: dt.date | None = None) -> str:
    """Одна строка со сроком до цели — общая для дашборда и месячного отчёта.

    `start` нужен тестам: без него срок считается от сегодняшнего дня, и любой
    тест с зашитой датой падает при смене месяца (так и случилось 01.01.2027).
    """
    step = float(PORTFOLIO_MONTHLY if monthly is None else monthly)
    parts = []
    for scenario in portfolio_eta(current, monthly=step, start=start):
        if scenario["months"] == 0:
            continue
        if scenario["months"] is None:
            parts.append(f"{rate_label(scenario['rate'])} — не достигается")
        else:
            parts.append(f"{rate_label(scenario['rate'])} — {scenario['label']} "
                         f"({scenario['months']} мес)")
    if not parts:
        return ""
    return f"📅 Срок при взносе {money_usd(step)} в месяц: " + "; ".join(parts)


def portfolio_progress(total: float | None, goal: float | None = None) -> dict:
    """Прогресс к цели по портфелю: собственный капитал, остаток и доля.

    total — СОБСТВЕННЫЙ капитал (рыночная стоимость минус долг по займам), а не
    рыночная стоимость: долг гасят живыми деньгами, и он удлиняет путь до цели,
    а не «висит строкой рядом». Долг вычитает вызывающий код (блок «Мои цели» в
    app.py), чтобы здесь не тянуть лишние источники данных.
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
