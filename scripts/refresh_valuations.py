"""Обновляет снимок Valueverse (data/valuations.json).

Запуск: python scripts/refresh_valuations.py

Дальше файл коммитится, и дашборд берёт числа оттуда — в облаке ключа
Valueverse нет и ходить в API оттуда не нужно.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.env import get  # noqa: E402
from src.valueverse import WINDOW_LABELS, load, save, snapshot  # noqa: E402


def cell(row: dict, window: str) -> str:
    """Значение P/FCFt для окна или прочерк: None — расчёта нет."""
    value = ((row.get("windows") or {}).get(window) or {}).get("p_fcf")
    return "—" if value is None else f"{value:,.2f}"


def main() -> int:
    if not get("VALUEVERSE_API_KEY"):
        print("Нет VALUEVERSE_API_KEY в .env")
        return 1

    data = snapshot()
    save(data)

    print(f"Снимок обновлён: {data['updated_at']}")
    print(f"Данные Valueverse на: {data.get('as_of') or '—'}")
    print(f"Токенов: {len(data['rows'])}, с расчётом: {sum(1 for r in data['rows'] if r['status'] == 'ok')}")

    head = "  ".join(f"{WINDOW_LABELS[w]:>9}" for w in ("7d", "30d", "90d", "180d", "365d", "annualized"))
    print(f"\n{'#':>3} {'SYM':<10} {head}   {'база, $':>16} {'годовой поток, $':>16}")
    for row in data["rows"]:
        cells = "  ".join(f"{cell(row, w):>9}" for w in ("7d", "30d", "90d", "180d", "365d", "annualized"))
        base = row.get("base")
        ann = ((row.get("windows") or {}).get("30d") or {}).get("annualized")
        print(
            f"{row.get('rank') or '-':>3} {row.get('symbol', ''):<10} {cells}   "
            f"{(f'{base:,.0f}' if base else '—'):>16} {(f'{ann:,.0f}' if ann else '—'):>16}  {row.get('status')}"
        )

    for err in data["errors"]:
        print(f"ОШИБКА {err}")

    old = load()
    if old.get("updated_at") and old.get("rows"):
        before = {r["slug"]: (r.get("windows") or {}).get("30d", {}).get("p_fcf") for r in old["rows"]}
        moves = [
            (r["symbol"], before.get(r["slug"]), (r.get("windows") or {}).get("30d", {}).get("p_fcf"))
            for r in data["rows"]
            if before.get(r["slug"]) is not None and (r.get("windows") or {}).get("30d", {}).get("p_fcf") is not None
        ]
        moves = [m for m in moves if abs(m[2] - m[1]) > 0.01]
        if moves:
            print("\nСдвиг 30-дневного P/FCFt с прошлого снимка:")
            for symbol, was, now in moves[:12]:
                print(f"  {symbol:<10} {was:>8.2f} → {now:>8.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
