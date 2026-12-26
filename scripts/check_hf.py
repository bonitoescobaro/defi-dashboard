"""Сторож за health factor лендинг-позиций.

Читает HF напрямую с цепи по каждому займу (Aave v3 Arbitrum/Base, HyperLend на
HyperEVM — форк Aave v3 с тем же `getUserAccountData`).

Форма — сторож, а не дайджест: пока все HF выше порога приближения, скрипт
печатает ПУСТО, и в Telegram ничего не уходит. При подходе к порогу, пробое или
возврате выше нормы печатает одну строку на позицию. Состояние пишется только
при срабатывании, иначе каждые полчаса уходил бы пустой сброс.

Пороги (CGS): приближение <= 1.60, решение <= 1.50, действие <= 1.40.
Пока HF держится в зоне «приближение/решение/действие», напоминание повторяется
не чаще раза в 12 часов — иначе тревога каждые полчаса читается как поломка.

Запуск из репозитория:
    .venv/Scripts/python.exe scripts/check_hf.py            # тихо, кроме срабатываний
    .venv/Scripts/python.exe scripts/check_hf.py --show-all # печатать всё (отладка)
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

import sys

sys.path.insert(0, str(REPO))

from src.wallet import (  # noqa: E402
    AAVE_V3_POOL,
    _SEL_ACCOUNT_DATA,
    _pad_address,
    _rpc,
    RPC,
    is_address,
)

STATE_PATH = REPO / "data" / "hf_state.json"
BALANCES_PATH = REPO / "data" / "balances.json"

# Пороги CGS. Переопределяются переменными окружения — для проверки сторожа
# (например, HF_NEAR=3 поднимает порог и заставляет сработать) и для подстройки.
NEAR = float(os.environ.get("HF_NEAR", 1.60))
WATCH = float(os.environ.get("HF_WATCH", 1.50))
ACTION = float(os.environ.get("HF_ACTION", 1.40))

REPEAT_AFTER_H = 12.0
ALL_FAILED_REPEAT_H = 6.0

# HyperLend на HyperEVM — форк Aave v3, тот же селектор getUserAccountData.
# Адрес пула из официальной документации проекта.
HYPERLEND_POOL = "0x00A89d7a5A02160f20150EbEA7a2b5E4879A1A8b"

VENUES: list[tuple[str, str, str]] = [
    ("arbitrum", "Aave v3 Arbitrum", AAVE_V3_POOL["arbitrum"]),
    ("base", "Aave v3 Base", AAVE_V3_POOL["base"]),
    ("hyperliquid", "HyperLend HyperEVM", HYPERLEND_POOL),
]

# HF при отсутствии долга возвращается как uint256 max — это не «безопасно», а
# «позиции нет». Такие строки пропускаем целиком.
_MAX_UINT = (1 << 256) - 1


def _load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    path = REPO / ".env"
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def load_addresses() -> list[str]:
    """Адреса: из .env (WALLET_ADDRESSES), иначе — из он-чейн среза."""
    raw = os.environ.get("WALLET_ADDRESSES") or _load_env().get("WALLET_ADDRESSES", "")
    parts = [p.strip() for p in raw.replace(";", ",").replace(" ", ",").split(",") if p.strip()]
    found = [p for p in parts if is_address(p)]
    if found:
        return found
    if BALANCES_PATH.exists():
        data = json.loads(BALANCES_PATH.read_text(encoding="utf-8"))
        return [a for a in (data.get("addresses") or []) if is_address(a)]
    return []


def read_hf(address: str, chain: str, pool: str) -> dict:
    """HF по одному адресу в одном пуле. Ошибку возвращает полем, а не падением."""
    try:
        data = _SEL_ACCOUNT_DATA + _pad_address(address)
        result = _rpc(RPC[chain], "eth_call", [{"to": pool, "data": data}, "latest"])
        raw = result.replace("0x", "")
        words = [int(raw[i : i + 64], 16) for i in range(0, 6 * 64, 64)]
        collateral, debt, _available, _lt, _ltv, hf_raw = words
        if debt == 0 or hf_raw >= _MAX_UINT - 1:
            return {"ok": True, "empty": True}
        return {
            "ok": True,
            "empty": False,
            "hf": hf_raw / 1e18,
            "collateral_usd": collateral / 1e8,
            "debt_usd": debt / 1e8,
            "lt": _lt / 1e4,
        }
    except Exception as exc:  # noqa: BLE001 — узел/сеть/селектор
        return {"ok": False, "error": str(exc)[:180]}


def zone(hf: float) -> str:
    if hf <= ACTION:
        return "action"
    if hf <= WATCH:
        return "watch"
    if hf <= NEAR:
        return "near"
    return "ok"


def drop_pct(hf: float) -> float:
    """Насколько должна упасть стоимость залога, чтобы HF дошёл до 1.0."""
    return (1.0 - 1.0 / hf) * 100.0


def load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 — повреждённый файл не должен глушить сторожа
            return {}
    return {}


def save_state(data: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def main() -> int:
    show_all = "--show-all" in sys.argv
    addresses = load_addresses()
    if not addresses:
        print("hf-check: не нашёл адреса кошельков (.env WALLET_ADDRESSES или data/balances.json)")
        return 1

    state = load_state()
    prev: dict = state.get("venues") or {}
    now = time.time()

    rows = []
    errors = []
    for address in addresses:
        short = f"{address[:6]}…{address[-4:]}"
        for chain, title, pool in VENUES:
            res = read_hf(address, chain, pool)
            if not res.get("ok"):
                errors.append(f"{title} / {short}: {res.get('error')}")
                continue
            if res.get("empty"):
                continue
            rows.append(
                {
                    "key": f"{chain}:{address.lower()}",
                    "venue": title,
                    "wallet": short,
                    "hf": res["hf"],
                    "collateral_usd": res["collateral_usd"],
                    "debt_usd": res["debt_usd"],
                    "zone": zone(res["hf"]),
                    "drop_to_liq_pct": drop_pct(res["hf"]),
                }
            )

    if not rows:
        last_fail = float(state.get("last_all_failed_at") or 0)
        if errors and (now - last_fail) / 3600.0 >= ALL_FAILED_REPEAT_H:
            state["last_all_failed_at"] = now
            save_state(state)
            print("hf-check: не удалось прочитать ни одной позиции — " + "; ".join(errors[:3]))
            return 0
        if show_all:
            print("hf-check: позиций с долгом не найдено;" + (" ошибки: " + "; ".join(errors) if errors else " ошибок нет"))
        return 0

    if show_all:
        for row in rows:
            print(f"{row['hf']:.2f} [{row['zone']}] {row['venue']} {row['wallet']} долг ${row['debt_usd']:,.0f}")
        if errors:
            print("ошибки чтения: " + "; ".join(errors))
        return 0

    messages: list[str] = []
    new_prev = dict(prev)
    for row in rows:
        key = row["key"]
        old = prev.get(key) or {}
        old_zone = old.get("zone")
        changed = old_zone is not None and old_zone != row["zone"]
        due = (now - float(old.get("notified_at") or 0)) / 3600.0 >= REPEAT_AFTER_H
        # Первый замер позиции — это база, а не событие: молчим, пока зона «ok».
        # Дальше тревожимся при смене зоны или при повторе, пока зона не «ok».
        if changed or (row["zone"] != "ok" and due):
            mark = {"action": "ДЕЙСТВИЕ", "watch": "РЕШЕНИЕ", "near": "ПРИБЛИЖЕНИЕ", "ok": "НОРМА"}[row["zone"]]
            line = (
                f"HF {row['hf']:.2f} [{mark}] — {row['venue']}, {row['wallet']}: "
                f"залог ${row['collateral_usd']:,.0f}, долг ${row['debt_usd']:,.0f}, "
                f"до ликвидации −{row['drop_to_liq_pct']:.0f}% по залогу"
            )
            if changed and old_zone is not None:
                line += f" (было {old.get('hf', 0):.2f})"
            messages.append(line)
            new_prev[key] = {**row, "notified_at": now, "prev_hf": old.get("hf"), "prev_zone": old_zone}
        else:
            new_prev[key] = {**row, "notified_at": old.get("notified_at"), "prev_hf": old.get("hf"), "prev_zone": old_zone}

    if messages:
        state["venues"] = new_prev
        state["updated_at"] = now
        save_state(state)
        print("Плечо: " + f"порог решения {WATCH:.2f}, действия {ACTION:.2f}")
        for m in messages:
            print(m)
        worst = min(rows, key=lambda r: r["hf"])
        print(
            f"Худший HF {worst['hf']:.2f} ({worst['venue']}, {worst['wallet']}); "
            f"портфельный залог ${sum(r['collateral_usd'] for r in rows):,.0f}, "
            f"долг ${sum(r['debt_usd'] for r in rows):,.0f}"
        )
        return 0

    if show_all:
        for row in rows:
            print(f"{row['hf']:.2f} [{row['zone']}] {row['venue']} {row['wallet']} долг ${row['debt_usd']:,.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
