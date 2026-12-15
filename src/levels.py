"""Ключевые точки: срабатывание цен и переход к следующему шагу.

Зачем: в разделах DCA и GM есть ключевые цены (докупка на просадке, сокращение
риска), но дашборд о них молчит, пока в него не заглянешь. Этот модуль хранит
лестницы точек и состояние «пройдена / ждём», а суточная (точнее, получасовая)
задача проверяет их по живой цене и пишет в Telegram, когда точка сработала.

Как считается срабатывание: цена дошла до точки **или ниже** — шаг пройден.
Это работает и когда задача запустилась после выходного, и когда цена проскочила
точку между проверками: пройденной окажется самая низкая из пересечённых точек,
остальные в этой же лестнице закроются вместе с ней, чтобы не путать историю.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "levels.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ladders(config_levels: dict) -> list[dict]:
    """Лестницы из config в виде, удобном для расчётов.

    Точка = база × (1 − просадка/100) — та же формула, что в разделах DCA и GM,
    поэтому дублировать цены в конфиге не нужно.
    """
    out = []
    for ladder in config_levels.get("ladders") or ():
        base = float(ladder.get("base") or 0)
        points = [base * (1 - float(drop) / 100.0)
                  for drop in ladder.get("drops") or ()]
        if not points and ladder.get("points"):
            points = [float(p) for p in ladder["points"]]
        out.append({
            "id": str(ladder["id"]),
            "title": str(ladder["title"]),
            "source": str(ladder.get("source") or ""),
            "asset": str(ladder.get("asset") or ""),
            "note": str(ladder.get("note") or ""),
            "base": base,
            "drops": [float(d) for d in ladder.get("drops") or ()],
            "points": points,
        })
    return out


def default_points(config_levels: dict) -> list[dict]:
    """Плоский список точек: по одной записи на каждую ступень каждой лестницы."""
    out: list[dict] = []
    for ladder in ladders(config_levels):
        for index, price in enumerate(ladder["points"]):
            out.append({
                "id": f"{ladder['id']}-{index + 1}",
                "ladder": ladder["id"],
                "title": ladder["title"],
                "source": ladder["source"],
                "asset": ladder["asset"],
                "note": ladder["note"],
                "price": price,
                "step": index + 1,
                "status": "ждём",
                "triggered_at": None,
                "triggered_price": None,
            })
    return out


def load() -> list[dict]:
    """Сохранённое состояние точек. Файла нет или он битый → пустой список."""
    try:
        raw = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("levels") or []
    if not isinstance(raw, list):
        return []
    return [r for r in raw if isinstance(r, dict)]


def load_file() -> dict:
    """Сырое содержимое файла состояния: уровни плюс служебные отметки."""
    try:
        raw = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save(levels: list[dict], meta: dict | None = None) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": _now_iso(),
        "levels": sorted(levels, key=lambda r: (str(r.get("ladder") or ""),
                                                int(r.get("step") or 0))),
    }
    if meta:
        payload["check"] = meta
    PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def merge(saved: list[dict], config_levels: dict) -> list[dict]:
    """Точки из config + сохранённые отметки о срабатывании.

    config — источник состава и цен, файл — источник истории. Точка, которой в
    файле нет, появляется как «ждём»; сработавшая остаётся сработавшей, даже если
    цену в config потом поправили.
    """
    by_id = {str(r.get("id")): r for r in saved}
    merged: list[dict] = []
    for point in default_points(config_levels):
        previous = by_id.get(point["id"]) or {}
        if previous.get("status") == "сработала":
            point["status"] = "сработала"
            point["triggered_at"] = previous.get("triggered_at")
            point["triggered_price"] = previous.get("triggered_price")
            point["price"] = float(previous.get("price") or point["price"])
        merged.append(point)
    return merged


def check(prices: dict[str, float], levels: list[dict], *,
          now: str | None = None) -> tuple[list[dict], list[dict]]:
    """Отмечает сработавшие точки. Возвращает (новое состояние, что сработало).

    Точка срабатывает, если цена дошла до неё или ниже. Если цена проскочила
    несколько ступеней одной лестницы, они закрываются вместе — иначе в истории
    появятся «сработавшие» точки, которых цена уже не коснётся.
    """
    stamp = now or _now_iso()
    fired: list[dict] = []
    by_ladder: dict[str, list[dict]] = {}
    for point in levels:
        by_ladder.setdefault(str(point.get("ladder")), []).append(point)

    for ladder_points in by_ladder.values():
        waiting = [p for p in ladder_points if p.get("status") != "сработала"]
        price = prices.get(str(waiting[0].get("asset")) if waiting else "")
        if price is None or price <= 0:
            continue
        hit = [p for p in waiting if price <= float(p["price"])]
        for point in hit:
            point["status"] = "сработала"
            point["triggered_at"] = stamp
            point["triggered_price"] = float(price)
            fired.append(point)
    return levels, fired


def next_point(levels: list[dict], ladder_id: str) -> dict | None:
    """Ближайшая несработавшая точка лестницы (или None, если лестница пройдена)."""
    waiting = [p for p in levels
               if str(p.get("ladder")) == ladder_id and p.get("status") != "сработала"]
    if not waiting:
        return None
    return min(waiting, key=lambda p: int(p.get("step") or 0))


def history(levels: list[dict]) -> list[dict]:
    """Сработавшие точки, свежие впереди."""
    fired = [p for p in levels if p.get("status") == "сработала"]
    return sorted(fired, key=lambda p: str(p.get("triggered_at") or ""), reverse=True)


def view(prices: dict[str, float], levels: list[dict]) -> list[dict]:
    """Строки для блока: по одной на лестницу — где стоим и сколько до точки."""
    rows: list[dict] = []
    seen: set[str] = set()
    for point in levels:
        ladder_id = str(point.get("ladder"))
        if ladder_id in seen:
            continue
        seen.add(ladder_id)
        target = next_point(levels, ladder_id)
        price = prices.get(str(point.get("asset")))
        distance = None
        if target and price:
            distance = (price - float(target["price"])) / price * 100
        rows.append({
            "id": ladder_id,
            "title": point.get("title"),
            "source": point.get("source"),
            "asset": point.get("asset"),
            "note": point.get("note"),
            "price": price,
            "target": target,
            "distance_pct": distance,
            "passed": sum(1 for p in levels
                          if str(p.get("ladder")) == ladder_id
                          and p.get("status") == "сработала"),
            "total": sum(1 for p in levels if str(p.get("ladder")) == ladder_id),
        })
    return rows


def message(fired: list[dict], prices: dict[str, float]) -> str:
    """Строка для Telegram о сработавших точках (пустая, если срабатываний нет)."""
    if not fired:
        return ""
    parts = []
    for point in sorted(fired, key=lambda p: str(p.get("ladder"))):
        price = prices.get(str(point.get("asset")))
        where = f"цена ${price:,.0f}" if price else "цена по данным CMC"
        parts.append(
            f"{point.get('title')}: точка ${float(point['price']):,.0f} сработала "
            f"({where}, {point.get('note')})"
        )
    return "Ключевая точка сработала — " + "; ".join(parts) + "."
