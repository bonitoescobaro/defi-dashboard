"""Суточный замер фактической доходности позиций в Fables.

Запускается планировщиком Hermes раз в сутки в режиме «без агента»: сам читает
позиции с цепи, дописывает замер в data/farm_history.json, коммитит и пушит —
чтобы график тренда был виден и в облачном дашборде. Печатает одну строку, она
же и уходит в Telegram.

Зачем: доходность за неполные сутки — шум, суточные комиссии пула гуляют в разы.
Один замер в день даёт тренд, по которому уже видно, стоит ли что-то менять.

Запуск вручную:
    ./.venv/Scripts/python scripts/farm_track.py            # записать, без отправки
    ./.venv/Scripts/python scripts/farm_track.py --push     # записать и запушить
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import env, fables, farm_history  # noqa: E402

DATA_FILE = "data/farm_history.json"
PUSH_TRIES = 3
PUSH_SLEEP_S = 5


def addresses() -> list[str]:
    raw = env.get("WALLET_ADDRESSES") or env.get("WALLET_ADDRESS") or ""
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def record_of(position: dict, now: datetime) -> dict:
    """Запись дневного замера по одной позиции."""
    return {
        "date": now.strftime("%Y-%m-%d"),
        "read_at": now.isoformat(timespec="seconds"),
        "pair": position["pair"],
        "range_id": position["range_id"],
        "status": position["status"],
        "in_range": position["in_range"],
        "days_open": round(position["days"], 4),
        "capital_usd": round(position["capital_usd"], 4),
        "fees_usd": round(position["fees_usd"], 6),
        "claimed_usd": round(position["claimed_usd"], 6),
        "unclaimed_usd": round(position["unclaimed_usd"], 6),
        "apr_pct": round(position["apr_pct"], 4) if position["apr_pct"] is not None else None,
        "share_of_active_pct": round(position["share_of_active_pct"], 6),
    }


def git(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                          text=True, check=check)


def push_history() -> tuple[bool, str]:
    """Коммит и пуш одного файла истории. Возвращает (получилось, пояснение)."""
    status = git(["status", "--porcelain", DATA_FILE]).stdout.strip()
    if not status:
        return True, "история не изменилась, коммит не нужен"
    git(["add", DATA_FILE])
    git(["commit", "-m", "Фарм: суточный замер доходности позиции"])
    last = ""
    for attempt in range(PUSH_TRIES):
        done = git(["push", "origin", "HEAD:main"], check=False)
        last = (done.stderr or done.stdout).strip()
        if done.returncode == 0:
            return True, "запушено"
        if attempt < PUSH_TRIES - 1:
            import time
            time.sleep(PUSH_SLEEP_S * (attempt + 1))
    return False, f"пуш не прошёл: {last[:160]}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true", help="закоммитить и запушить историю")
    parser.add_argument("--dry", action="store_true", help="только показать, ничего не писать")
    args = parser.parse_args()

    now = datetime.now().astimezone()
    snapshot = fables.portfolio(addresses())
    live = snapshot["live"]
    if not live:
        print(f"Fables: активных позиций нет ({snapshot['reason'] or 'все диапазоны закрыты'}).")
        return 1

    records = farm_history.load()
    written = []
    for position in live:
        entry = record_of(position, now)
        records = farm_history.append(records, entry)
        written.append(entry)

    if not args.dry:
        farm_history.save(records)

    parts = []
    for entry in written:
        apr = "—" if entry["apr_pct"] is None else f"{entry['apr_pct']:.2f}%"
        parts.append(
            f"{entry['pair']}: ${entry['capital_usd']:,.2f}, комиссий ${entry['fees_usd']:.4f} "
            f"за {entry['days_open']:.1f} дн → {apr} годовых "
            f"({entry['status']}, доля активной ликв. {entry['share_of_active_pct']:.4f}%)"
        )

    summary = "Fables. " + " | ".join(parts)
    trends = []
    for entry in written:
        trend = farm_history.trend(records, entry["pair"])
        if trend["count"] > 1 and trend["mean_apr"] is not None:
            trends.append(f"{entry['pair']}: замеров {trend['count']}, средняя {trend['mean_apr']:.2f}%")
    if trends:
        summary += ". История — " + ", ".join(trends) + "."

    if args.dry:
        print(summary + " (сухой прогон, файл не тронут)")
        return 0

    if args.push:
        ok, note = push_history()
        summary += f" {note[0].upper()}{note[1:]}."
        if not ok:
            print(summary)
            return 1
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
