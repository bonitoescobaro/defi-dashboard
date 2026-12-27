"""Месячный отчёт: снимок портфеля + расчёт доходности + текст для Telegram.

Запуск:
    ./.venv/Scripts/python scripts/monthly_report.py            # только посчитать
    ./.venv/Scripts/python scripts/monthly_report.py --push     # снимок + коммит в git
    ./.venv/Scripts/python scripts/monthly_report.py --deposits 100 --push

Скрипт идемпотентен: повторный запуск за ту же дату перезаписывает снимок,
а не добавляет второй.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.data import portfolio_snapshot  # noqa: E402
from src.goals import eta_line  # noqa: E402
from src.goals import money_usd as goal_money_usd  # noqa: E402
from src.goals import portfolio_progress  # noqa: E402
from src.history import add_snapshot, load, monthly_report, summary  # noqa: E402

MSK = timezone(timedelta(hours=3))
MONTHS_RU = (
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
)


def money(value: float) -> str:
    return f"${value:,.0f}"


def build_text(day: str, total: float, deposits: float,
               debt: float | None = None) -> str:
    rows = load()
    months = monthly_report(rows)
    summ = summary(rows, months)

    year, month = int(day[:4]), int(day[5:7])
    # Цель — от СОБСТВЕННОГО капитала, ровно как в дашборде: рыночная стоимость минус
    # долг по займам. Пока отчёт брал брутто, он показывал пройденный путь больше
    # дашборда на ту же долю долга — две цифры одного прогресса.
    net = max(total - float(debt or 0.0), 0.0)
    goal = portfolio_progress(net)
    if goal["reached"]:
        goal_line = (
            f"🎯 Цель «Портфель» {goal_money_usd(goal['goal'])}: достигнута "
            f"({goal_money_usd(goal['current'])})"
        )
    else:
        goal_line = (
            f"🎯 Цель «Портфель»: {goal_money_usd(goal['current'])} из "
            f"{goal_money_usd(goal['goal'])} — {goal['share']:.1f}%, "
            f"осталось {goal_money_usd(goal['remaining'])}"
        )

    lines = [
        f"📊 Отчёт за {MONTHS_RU[month - 1]} {year}",
        "",
        f"Портфель: {money(total)}",
        goal_line,
    ]
    _eta = eta_line(net)
    if _eta:
        lines.append(_eta)

    if months:
        cur = next((m for m in reversed(months) if m["points"] >= 2), months[-1])
        cur_label = f"{MONTHS_RU[int(cur['month'][5:7]) - 1]} {cur['month'][:4]}"
        sign = "🟢" if cur["return_pct"] >= 0 else "🔴"
        lines.append(
            f"Доходность месяца ({cur_label}): {sign} {cur['return_pct']:+.2f}% "
            f"({cur['growth_usd']:+,.0f}$)"
        )
    lines.append(f"Взносы за месяц: {money(deposits)}")

    if len(months) > 1:
        lines += ["", "📑 По месяцам:"]
        shown = 0
        for m in months:
            if m["points"] < 2:  # месяц только начался — показывать нечего
                continue
            mark = "🟢" if m["return_pct"] >= 0 else "🔴"
            lines.append(f"{mark} {m['month']}: {m['return_pct']:+.2f}%")
            shown += 1
        if not shown:
            lines.pop()
            lines.pop()

    lines += [
        "",
        f"➕ С начала учёта ({summ.get('start_date', '—')}): "
        f"{summ['cum_return_pct']:+.2f}%, вложено {money(summ['deposits'])}",
    ]

    months_count = len(months)
    if months_count >= 3:
        avg = summ["cum_return_pct"] / months_count
        lines.append(f"При таких темпах ~{avg * 12:+.0f}% в год")
    else:
        lines.append(f"Годовую оценку пока не считаю: истории {months_count} мес.")

    lines += ["", f"#портфель #отчёт"]
    return "\n".join(lines)


def git_push(message: str) -> str:
    cmds = [
        ["git", "add", "data/history.json"],
        ["git", "-c", "user.name=Sergey", "-c", "user.email=sergey@local",
         "commit", "-q", "-m", message],
        ["git", "push", "origin", "main"],
    ]
    out = ""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    for cmd in cmds:
        proc = subprocess.run(
            cmd, cwd=ROOT, capture_output=True, text=True, timeout=180, env=env,
        )
        out += (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 and "nothing to commit" not in out:
            return f"git: ошибка на `{' '.join(cmd[:2])}`: {out.strip()[:300]}"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--deposits", type=float, default=None,
                        help="сколько денег внесено в портфель за месяц, $ "
                             "(если не указано — сохраняется прежнее значение)")
    parser.add_argument("--push", action="store_true", help="закоммитить снимок в git")
    parser.add_argument("--date", default=None, help="дата снимка YYYY-MM-DD")
    args = parser.parse_args()

    day = args.date or datetime.now(MSK).strftime("%Y-%m-%d")

    # Взносы: если не передали — не затираем то, что уже записано за эту дату.
    deposits = args.deposits
    if deposits is None:
        existing = next((r for r in load() if r["date"] == day), None)
        deposits = float(existing.get("deposits", 0.0)) if existing else 0.0

    try:
        _, total, _, err = portfolio_snapshot()
    except Exception as exc:
        print(f"❌ Не удалось посчитать портфель: {exc}")
        return 1

    if err:
        print(f"⚠️ Цены: {err}")

    # Долг — в снимок: с 27.12.2026 в истории фиксируются оба числа (рыночная
    # стоимость и собственный капитал), чтобы цель и график считались от одного.
    try:
        from src.zerion import load as _zerion_load

        snap_debt = sum(
            float(r.get("usd") or 0) for r in (_zerion_load().get("loans") or [])
        )
    except Exception as exc:  # noqa: BLE001 — снимок без долга лучше, чем без снимка
        print(f"⚠️ Долг не прочитался, снимок будет без собственного капитала: {exc}")
        snap_debt = None

    add_snapshot(day, total, deposits, note="автоснимок месячного отчёта", debt=snap_debt)
    print(build_text(day, total, deposits, debt=snap_debt))
    if snap_debt is not None:
        print(f"Собственный капитал: ${total - snap_debt:,.0f} (рыночная ${total:,.0f} − долг ${snap_debt:,.0f})")

    if args.push:
        push_err = git_push(f"Отчёт: снимок портфеля на {day}")
        if push_err:
            print(f"\n⚠️ {push_err}")
        else:
            print("\n✅ Снимок отправлен в репозиторий")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())