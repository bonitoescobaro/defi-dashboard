"""Обновляет он-чейн срез data/balances.json из Zerion.

Запуск: python scripts/refresh_balances.py
Дальше файл коммитится в репозиторий, и дашборд берёт количества оттуда —
в облаке ключа Zerion нет и ходить в API оттуда не нужно.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.env import get  # noqa: E402
from src.zerion import load, save, snapshot  # noqa: E402


def addresses() -> list[str]:
    raw = get("WALLET_ADDRESSES").replace(";", ",").replace("\n", ",")
    return [a.strip() for a in raw.split(",") if a.strip()]


def main() -> int:
    addrs = addresses()
    if not addrs:
        print("Нет WALLET_ADDRESSES в .env")
        return 1

    data = snapshot(addrs)
    save(data)

    print(f"Срез обновлён: {data['updated_at']}")
    print(f"Чистая стоимость: ${data['net_worth']:,.2f} (позиций просмотрено: {data['positions_seen']})")
    print("Группы: " + ", ".join(
        f"{k} ${v['usd']:,.0f}" for k, v in list(data["groups"].items())[:8]
    ))
    if data["loans"]:
        print("Займы: " + ", ".join(
            f"{r['symbol']} ${r['usd']:,.0f} ({r['protocol']}, {r['chain']})" for r in data["loans"]
        ))
    if data["locks"]:
        print("Залочено/стейк: " + ", ".join(
            f"{r['symbol']} ${r['usd']:,.0f} ({r['protocol']})" for r in data["locks"]
        ))
    if data["extras"]:
        print("Вне конфига: " + ", ".join(
            f"{r['symbol']} ({r['protocol']}) ${r['usd']:,.0f}" for r in data["extras"]
        ))
    if data.get("excluded"):
        print("Исключено (не нетто-позиция): " + ", ".join(
            f"{r['symbol']} ({r['protocol']}) ${r['usd']:,.0f}" for r in data["excluded"]
        ))
    for err in data["errors"]:
        print(f"ОШИБКА {err}")

    old = load()
    if old.get("net_worth"):
        drift = data["net_worth"] - old["net_worth"]
        print(f"Было ${old['net_worth']:,.2f} → изменение {drift:+,.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
