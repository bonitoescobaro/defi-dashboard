"""Проверка ключевых точек: сработала — сообщаем и идём к следующей.

Запускается планировщиком каждые полчаса **без агента**: пока ничего не сработало,
вывод пустой и в Telegram ничего не уходит; когда цена дошла до точки, уходит одна
строка. Состояние лежит в `data/levels.json` и коммитится, чтобы блок «Ключевые
точки» в дашборде показывал то же, что ушло в сообщение.

Цены берутся из внешних источников: сначала CoinMarketCap, при сбое — DeFiLlama
(ключ не нужен, поэтому проверка продолжает работать при пустом CMC_API_KEY).

Запуск вручную:
    ./.venv/Scripts/python scripts/check_levels.py            # проверить, без пуша
    ./.venv/Scripts/python scripts/check_levels.py --push      # проверить и запушить
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import levels  # noqa: E402
from src.config import KEY_LEVELS  # noqa: E402
from src.prices import get_prices  # noqa: E402

# id монет в CoinMarketCap для тех активов, что встречаются в лестницах.
ASSET_IDS: dict[str, int] = {"ETH": 1027, "BTC": 1}
DATA_FILE = "data/levels.json"
PUSH_TRIES = 3
SILENT_HOURS = 3.0  # если источник цен молчит дольше — предупреждаем, но не чаще раза в 3 ч


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _hours_since(value: str | None) -> float | None:
    stamp = _parse_iso(value)
    if not stamp:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - stamp).total_seconds() / 3600.0


def assets_in_ladders() -> list[str]:
    out: list[str] = []
    for ladder in levels.ladders(KEY_LEVELS):
        if ladder["asset"] and ladder["asset"] not in out:
            out.append(ladder["asset"])
    return out


def git(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True,
                          text=True, check=check)


def push_state() -> tuple[bool, str]:
    if not git(["status", "--porcelain", DATA_FILE]).stdout.strip():
        return True, "состояние не изменилось"
    git(["add", DATA_FILE])
    git(["commit", "-m", "Ключевые точки: отметка о срабатывании"])
    last = ""
    for attempt in range(PUSH_TRIES):
        done = git(["push", "origin", "HEAD:main"], check=False)
        last = (done.stderr or done.stdout).strip()
        if done.returncode == 0:
            return True, "запушено"
        if attempt < PUSH_TRIES - 1:
            time.sleep(5 * (attempt + 1))
    return False, f"пуш не прошёл: {last[:160]}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true", help="закоммитить и запушить состояние")
    parser.add_argument("--dry", action="store_true", help="показать, ничего не писать")
    args = parser.parse_args()

    state = levels.merge(levels.load(), KEY_LEVELS)
    previous = levels.load_file().get("check") or {}
    assets = assets_in_ladders()
    wanted = {a: ASSET_IDS[a] for a in assets if a in ASSET_IDS}
    prices, source, error = get_prices(wanted)

    if not prices:
        quiet = (_hours_since(previous.get("last_warn_at")) or 99) < SILENT_HOURS
        if args.dry or quiet:
            return 0
        if not args.dry:
            levels.save(state, {**previous, "last_warn_at": levels._now_iso(),
                                "warn": str(error)[:200]})
            if args.push:
                push_state()
        print(f"Ключевые точки: цены не подтянулись — {error}. Проверка пропущена.")
        return 0

    state, fired = levels.check(prices, state)
    now = levels._now_iso()

    if not fired:
        # Ничего не сработало — файл не переписываем: иначе коммит уходил бы каждые
        # полчаса, а состояние не менялось. Пустой вывод = в Telegram ничего не уходит.
        if args.dry:
            print("Ключевые точки: ничего не сработало.")
        return 0

    if args.dry:
        print(levels.message(fired, prices))
        return 0

    levels.save(state, {**previous, "ok_at": now, "source": source,
                        "prices": {k: round(v, 4) for k, v in prices.items()}})

    text = levels.message(fired, prices)
    note = ""
    if args.push:
        ok, message = push_state()
        note = f" {message[0].upper()}{message[1:]}."
        if not ok:
            print(text + note)
            return 1
    next_points = []
    for ladder in levels.ladders(KEY_LEVELS):
        target = levels.next_point(state, ladder["id"])
        if target:
            next_points.append(f"{ladder['title']} — следующая ${float(target['price']):,.0f}")
    if next_points:
        text += " Дальше: " + "; ".join(next_points) + "."
    print(text + note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
