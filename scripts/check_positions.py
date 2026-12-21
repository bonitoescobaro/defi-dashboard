"""Наблюдатель за LP-позициями: выход из диапазона и подход к границе.

Запускается планировщиком Hermes раз в час без модели: читает позиции с цепи
(Fables — своей линзой, Uniswap V3 и Aerodrome Slipstream — как NFT-позиции),
сравнивает с прошлым состоянием и печатает строку только когда что-то
изменилось. Пустой вывод = в Telegram ничего не уходит.

Зачем отдельный скрипт, а не задача с моделью: решение принимает Сергей,
диапазоны выставляет он же. От машины нужен только факт «вышел / подошёл» и
цифры, а это считается детерминированно — модель тут добавила бы задержку,
стоимость и риск выдумать лишнее.

    ./.venv/Scripts/python scripts/check_positions.py --dry     # показать, что скажет
    ./.venv/Scripts/python scripts/check_positions.py --push    # записать состояние и запушить
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import cl, config, env, fables, farm_history, watch  # noqa: E402

STATE = ROOT / "data" / "positions_state.json"
PUSH_TRIES = 3


def addresses() -> list[str]:
    raw = env.get("WALLET_ADDRESSES") or env.get("WALLET_ADDRESS") or ""
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def load_state() -> dict:
    return watch.load_state()


def save_state(state: dict) -> None:
    watch.save_state(state)


def read_positions() -> tuple[list[dict], list[str]]:
    """Все живые позиции со всех площадок + список того, что не прочиталось."""
    records = farm_history.load()
    problems: list[str] = []
    live: list[dict] = []

    for name, snapshot in (
        ("Fables", fables.portfolio(addresses())),
        ("Uniswap v3 / Aerodrome", cl.portfolio(addresses(),
                                               first_seen=cl.first_seen_map(records))),
    ):
        live.extend(snapshot["live"])
        if snapshot.get("reason"):
            problems.append(f"{name}: {snapshot['reason']}")
    # Наблюдатель тоже смотрит только на площадки с капиталом: иначе он каждый час
    # проверяет закрытые позиции и присылает тревоги про пустоту.
    live = farm_history.active_positions(live, getattr(config, "FARM_VENUES", None))
    # У классического AMM нет полосы: следить за границами там нечего, а полей
    # тика/цены у такой позиции нет вовсе.
    live = [p for p in live if p.get("kind") != "amm"]
    return live, problems


def git_push(message: str) -> str:
    cmds = [
        ["git", "add", "data/positions_state.json"],
        ["git", "-c", "user.name=Sergey", "-c", "user.email=sergey@local",
         "commit", "-q", "-m", message],
        ["git", "push", "origin", "main"],
    ]
    out = ""
    for cmd in cmds:
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=180)
        out += (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 and "nothing to commit" not in out:
            return f"git: ошибка на `{' '.join(cmd[:2])}`: {out.strip()[:200]}"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry", action="store_true", help="только показать, файл не трогать")
    parser.add_argument("--push", action="store_true", help="закоммитить состояние в git")
    args = parser.parse_args()

    try:
        positions, problems = read_positions()
    except Exception as exc:  # noqa: BLE001 — сеть на этой машине падает штатно
        print(f"LP-позиции не прочитались: {type(exc).__name__}: {exc}")
        return 1

    if not positions:
        if args.dry:
            print("Наблюдатель: живых позиций нет — " + ("; ".join(problems) or "все диапазоны закрыты"))
        return 0

    records = farm_history.load()
    states = watch.all_positions(positions, records)
    now = time.time()
    prev = load_state()
    alerts = watch.transitions(states, prev, now)

    if alerts:
        for alert in alerts:
            print(watch.message(alert))
        for problem in problems:
            print(f"⚠️ Не прочиталось — {problem}")
    elif args.dry:
        nearest = min((s for s in states if s["nearest_pct"] is not None),
                      key=lambda s: s["nearest_pct"], default=None)
        tail = ""
        if nearest:
            tail = (f" Ближайшая к границе — {nearest['label']}: до {nearest['nearest']} "
                    f"{nearest['nearest_pct']:+.1f}%")
        print("Наблюдатель: все позиции в диапазоне." + tail)

    if args.dry:
        return 0

    save_state(watch.state_of(states, prev, alerts, now))
    if args.push and alerts:
        err = git_push(f"Наблюдатель: {alerts[0]['kind']} — {alerts[0]['label']}")
        if err:
            print(f"⚠️ {err}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
