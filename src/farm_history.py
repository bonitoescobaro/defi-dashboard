"""История фактической доходности позиций в Fables по дням.

Зачем: доходность одной позиции за неполные сутки — шум (суточные комиссии пула
гуляют в разы). Чтобы видеть тренд, а не одну цифру, суточная задача пишет замер
в data/farm_history.json, а дашборд показывает ряд.

Формат записи: день, время чтения, пара, идентификатор диапазона, капитал,
комиссии, доходность по факту, доля активной ликвидности, статус диапазона.
Одна запись на день и диапазон: повторный замер в тот же день заменяет прежний.
"""

from __future__ import annotations

import json
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "farm_history.json"
# Хватает года с запасом: файл маленький, а история не должна обрезаться незаметно.
KEEP = 400


def load() -> list[dict]:
    """История замеров. Файла нет или он битый → пустой список, без исключений."""
    try:
        raw = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("records") or []
    if not isinstance(raw, list):
        return []
    return [r for r in raw if isinstance(r, dict)]


def save(records: list[dict]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    trimmed = sorted(records, key=lambda r: (str(r.get("date") or ""), str(r.get("pair") or "")))
    PATH.write_text(json.dumps(trimmed[-KEEP:], ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def _identity(record: dict) -> tuple[str, ...]:
    """Опознаватель позиции: `key` (сеть:позиция), иначе пара и диапазон.

    Он нужен потому, что пары у разных площадок совпадают («WETH/USDC» на
    Uniswap и на Aerodrome) — по одной паре замеры затирали бы друг друга.
    """
    key = record.get("key")
    if key:
        # Приводим к нижнему регистру: адреса и id приходят то так, то так, и
        # «0xFFD0…» с «0xffd0…» иначе читались бы как две разные позиции.
        return (str(key).lower(),)
    return (str(record.get("pair") or ""), str(record.get("range_id") or "").lower())


def append(records: list[dict], record: dict) -> list[dict]:
    """Добавляет замер, заменяя прежний за тот же день и ту же позицию."""
    ident = _identity(record)
    day = record.get("date")
    kept = [r for r in records
            if not (r.get("date") == day and _identity(r) == ident)]
    kept.append(record)
    kept.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("label") or r.get("pair") or "")))
    return kept[-KEEP:]


def position_key(position: dict) -> str:
    """Ключ позиции для истории и наблюдателя: «сеть:id», в нижнем регистре.

    Одна формула на всех, кто пишет и читает замеры: суточная задача, наблюдатель
    за диапазоном и график. Разойдись они — замеры просто перестали бы находиться.
    """
    key = position.get("key")
    if key:
        return str(key).lower()
    return f"{position.get('chain') or 'robinhood'}:{position.get('range_id', '')}".lower()


def for_pair(records: list[dict], pair: str) -> list[dict]:
    """Замеры по паре, старые впереди — в порядке, удобном для графика."""
    rows = [r for r in records if r.get("pair") == pair and r.get("apr_pct") is not None]
    return sorted(rows, key=lambda r: str(r.get("date") or ""))


def trend(records: list[dict], pair: str) -> dict:
    """Сводка по паре: число замеров, первый и последний, средняя по дням."""
    rows = for_pair(records, pair)
    aprs = [float(r["apr_pct"]) for r in rows]
    return {
        "pair": pair,
        "points": rows,
        "count": len(rows),
        "first": rows[0] if rows else None,
        "last": rows[-1] if rows else None,
        "mean_apr": (sum(aprs) / len(aprs)) if aprs else None,
    }
