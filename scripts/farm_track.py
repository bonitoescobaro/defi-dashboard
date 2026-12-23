"""Суточный замер фактической доходности LP-позиций.

Запускается планировщиком Hermes раз в сутки в режиме «без агента»: сам читает
активные позиции с цепи (Fables — своей линзой, Uniswap V3 и Aerodrome
Slipstream — как NFT-позиции), дописывает по каждой замер в
data/farm_history.json, коммитит и пушит — чтобы график комиссий был виден и в
облачном дашборде. Печатает одну строку, она же и уходит в Telegram.

Мерятся только площадки из FARM_VENUES (src/config.py): у Сергея капитал стоит в
одном пуле, и закрытые позиции не должны писать нули в историю — по этим средним
он выбирает, где держать деньги.

Зачем: доходность за неполные сутки — шум, суточные комиссии пула гуляют в разы.
Один замер в день по всем позициям даёт тренд, а дашборд показывает разницу между
соседними замерами как «комиссии за сутки» в долларах.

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

from src import amm, cl, config, env, fables, farm_history  # noqa: E402

DATA_FILE = "data/farm_history.json"
EXTRA_FILES = ("data/amm_positions.json",)   # якоря позиций, которые держит протокол
PUSH_TRIES = 3
PUSH_SLEEP_S = 5

# Короткие подписи площадок для столбиков: в легенде длинные названия не читаются.
VENUE_LABELS = {"uniswap v3": "Uniswap v3 (Arbitrum)",
                "aerodrome slipstream": "Aerodrome CL (Base)"}


def addresses() -> list[str]:
    raw = env.get("WALLET_ADDRESSES") or env.get("WALLET_ADDRESS") or ""
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def label_of(position: dict) -> str:
    """Подпись позиции для графика: площадка + пара."""
    venue = str(position.get("venue") or "")
    if not venue:
        return f"Fables {position['pair']}"
    return f"{VENUE_LABELS.get(venue.lower(), venue)} {position['pair']}"


def record_of(position: dict, now: datetime) -> dict:
    """Запись дневного замера по одной позиции."""
    return {
        "date": now.strftime("%Y-%m-%d"),
        "read_at": now.isoformat(timespec="seconds"),
        "label": label_of(position),
        "key": farm_history.position_key(position),
        "venue": position.get("venue") or "Fables",
        "chain": position.get("chain") or "robinhood",
        "pair": position["pair"],
        "range_id": position["range_id"],
        "status": position["status"],
        "in_range": position["in_range"],
        "days_open": round(position["days"], 4) if position["days"] else None,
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
    status = git(["status", "--porcelain", DATA_FILE, *EXTRA_FILES]).stdout.strip()
    if not status:
        return True, "история не изменилась, коммит не нужен"
    git(["add", DATA_FILE, *EXTRA_FILES])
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
    records = farm_history.load()
    cl_snapshot = cl.portfolio(addresses(), first_seen=cl.first_seen_map(records))
    # Позиции, которые держит протокол, читаем из индексатора — но только те пулы,
    # которых нет среди уже прочитанных из контракта (см. pools_read_from_contract).
    amm_snapshot = amm.positions(addresses(),
                                 known_pools=farm_history.pools_read_from_contract(cl_snapshot["live"]))
    snapshots = (
        ("Fables", fables.portfolio(addresses())),
        ("Uniswap v3 / Aerodrome", cl_snapshot),
        ("vfat / Aerodrome AMM", amm_snapshot),
    )
    live: list[dict] = []
    problems: list[str] = []
    for name, snapshot in snapshots:
        live.extend(snapshot["live"])
        if snapshot.get("reason"):
            problems.append(f"{name}: {snapshot['reason']}")
    # Мерим только площадки, где реально стоит капитал: закрытая позиция иначе
    # пишет нули в историю и портит средние, по которым выбирается пул.
    live = farm_history.active_positions(live, getattr(config, "FARM_VENUES", None))
    if not live:
        print("LP-позиций нет: " + ("; ".join(problems) or "все диапазоны закрыты") + ".")
        return 1

    written = []
    for position in live:
        entry = record_of(position, now)
        records = farm_history.append(records, entry)
        written.append(entry)

    if not args.dry:
        farm_history.save(records)
        # Якоря для позиций, чьи комиссии не читаются отдельным полем: прирост
        # стоимости вклада считается от первого замера. Только для них — у NFT
        # якорь не нужен, комиссии там читаются из состояния пула.
        amm.save_anchors(amm.refresh_anchors([p for p in live if p.get("kind") == "amm"]))

    parts = []
    for entry in written:
        apr = "—" if entry["apr_pct"] is None else f"{entry['apr_pct']:.2f}%"
        age = ("—" if entry["days_open"] is None
               else (f"{entry['days_open'] * 24:.1f} ч" if entry["days_open"] < 1
                     else f"{entry['days_open']:.1f} дн"))
        parts.append(
            f"{entry['label']}: ${entry['capital_usd']:,.2f}, комиссий ${entry['fees_usd']:.4f} "
            f"за {age} → {apr} годовых ({entry['status']})"
        )

    summary = "Фарм. " + " | ".join(parts)
    trends = []
    for name in sorted({e["label"] for e in written}):
        values = [r["apr_pct"] for r in records if r.get("label") == name and r.get("apr_pct") is not None]
        if len(values) > 1:
            trends.append(f"{name}: замеров {len(values)}, средняя {sum(values) / len(values):.2f}%")
    if trends:
        summary += ". История — " + ", ".join(trends) + "."
    if problems:
        summary += " Не прочиталось — " + "; ".join(problems) + "."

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
