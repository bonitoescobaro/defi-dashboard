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
from datetime import datetime, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "farm_history.json"
# Хватает года с запасом: файл маленький, а история не должна обрезаться незаметно.
KEEP = 400
# Площадка по умолчанию: у записей Fables поля `venue` нет и не было.
DEFAULT_VENUE = "Fables"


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


def venue_of(record: dict) -> str:
    """Площадка записи или позиции: у Fables поля нет, поэтому «Fables»."""
    return str(record.get("venue") or DEFAULT_VENUE)


def keep_venue(record: dict, venues=None) -> bool:
    """Подходит ли площадка записи под список активных (пусто/None — подходят все).

    Сравнение по началу строки: у одной площадки бывает несколько видов позиций
    («Aerodrome Slipstream» и «Aerodrome (LP в протоколе)»), и держать их в списке
    по отдельности значит забыть одну из них при следующей правке.
    """
    if not venues:
        return True
    venue = venue_of(record).lower()
    return any(venue.startswith(str(v).lower()) for v in venues)


def pools_read_from_contract(positions: list[dict]) -> tuple[str, ...]:
    """Пулы, которые уже прочитаны из контракта (NFT-позиции).

    Нужны, чтобы не взять ту же позицию второй раз из индексатора как «LP, который
    держит протокол»: тогда в таблице и в истории появляется двойник — та же пара,
    тот же капитал, а «комиссиями» становится изменение стоимости вклада.
    """
    return tuple(sorted({
        str(p.get("pool") or p.get("range_id") or "").lower()
        for p in positions if (p.get("pool") or p.get("range_id"))
    }))


def active_positions(positions: list[dict], venues=None) -> list[dict]:
    """Только позиции тех площадок, где реально стоит капитал.

    Нужна одна формула на всех: таблицу, наблюдателя, суточный замер и график
    питает один и тот же список. Иначе закрытая позиция продолжает мерить ноль и
    засоряет историю, а у Сергея после переноса всех денег в один пул в таблице
    остаются строки, которых уже нет.
    """
    return [p for p in positions if keep_venue(p, venues)]


def _moment(record: dict) -> datetime | None:
    """Момент замера без таймзоны: пара «date» + «read_at», иначе только дата."""
    raw = record.get("read_at")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return dt.replace(tzinfo=None)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(str(record.get("date")))
    except (TypeError, ValueError):
        return None


def daily_fees(records: list[dict], venues=None, since=None) -> list[dict]:
    """Сколько комиссий заработала позиция за сутки: [{date, per_day, …}].


    Считается разницей между соседними замерами, делённой на число дней между
    ними: суточная задача пишет один замер в день, поэтому обычно это и есть
    «комиссии за сутки». Пропущенный день (задача не отработала) не превращается
    в двойной заработок — делится на фактический интервал, а интервал пишется в
    поле `days`, чтобы это было видно.

    Отрицательная разница отбрасывается: комиссии у нас «собранные + накопленные»
    и только растут, а падение означает пересоздание позиции или сброс якоря
    собранного — это не убыток и не заработок.

    `since` (ISO-дата) скрывает столбики раньше этой даты, но замер до неё
    остаётся точкой отсчёта — иначе первый день периода остался бы без значения.
    Нужно, когда условия позиции менялись: до переноса денег в пул на нём стояли
    единицы долларов, и бары того периода — шум, который к текущей доходности
    отношения не имеет. История при этом остаётся целой: отсекается только показ.
    """
    series: dict[str, list[dict]] = {}
    for record in records:
        if record.get("fees_usd") is None or not keep_venue(record, venues):
            continue
        # Замеры до `since` остаются в ряду как точка отсчёта: без предыдущего
        # значения первый день периода остался бы без столбика. Отсекается только
        # показ, а не расчёт.
        series.setdefault(_identity(record)[0], []).append(record)

    out: list[dict] = []
    for key, rows in series.items():
        rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("read_at") or "")))
        for prev, cur in zip(rows, rows[1:]):
            first, last = _moment(prev), _moment(cur)
            if first is None or last is None:
                continue
            days = (last - first).total_seconds() / 86400.0
            if days <= 0:
                continue
            if since and str(cur.get("date") or "") < str(since):
                continue
            delta = float(cur["fees_usd"]) - float(prev["fees_usd"])
            if delta < 0:
                continue
            out.append({
                "date": str(cur.get("date") or ""),
                "key": key,
                "label": str(cur.get("label") or cur.get("pair") or "позиция"),
                "per_day": delta / days,
                "delta": delta,
                "days": days,
                "capital_usd": float(cur.get("capital_usd") or 0.0),
            })
    out.sort(key=lambda r: (r["date"], r["label"]))
    return out


def fee_summary(rows: list[dict]) -> list[dict]:
    """Сводка по позициям: средние комиссии в сутки, капитал и доходность по ним."""
    by_label: dict[str, list[dict]] = {}
    for row in rows:
        by_label.setdefault(row["label"], []).append(row)

    out = []
    for label, items in by_label.items():
        per_day = sum(i["per_day"] for i in items) / len(items)
        capitals = [i["capital_usd"] for i in items if i["capital_usd"] > 0]
        capital = sum(capitals) / len(capitals) if capitals else 0.0
        out.append({
            "label": label,
            "per_day": per_day,
            "days": sum(i["days"] for i in items),
            "fees": sum(i["delta"] for i in items),
            "measures": len(items),
            "capital_usd": capital,
            "capital_min": min(capitals) if capitals else 0.0,
            "capital_max": max(capitals) if capitals else 0.0,
            "apr_pct": (per_day * 365 / capital * 100) if capital > 0 else None,
        })
    out.sort(key=lambda r: -(r["fees"]))
    return out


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
