"""Наблюдатель за LP-позициями: где граница полосы, близко ли она и сколько стоит простой.

Смысл — не заменить решение Сергея, а вовремя подать факт: позиция вышла из
диапазона (или вот-вот выйдет), сколько до границы в процентах цены, и сколько
комиссий теряется в день простоя. Диапазоны он выставляет сам, поэтому
исполнителя здесь нет — только наблюдение и текст.

Границы считаются той же функцией, что и цена в позиции (`price_in_quote`), иначе
расстояния поехали бы: тики — логарифмическая шкала, и «проценты до границы» не
равны разнице тиков.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from src.cl import price_in_quote
from src.farm_history import position_key

STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "positions_state.json"

NEAR_PCT = 5.0      # «у границы»: цена ближе этого процента к краю полосы
REPEAT_H = 12.0     # пока позиция вне диапазона, напоминать не чаще, чем раз в N часов
HISTORY_TAIL = 6    # сколько последних замеров берём для оценки темпа, $/день


def load_state() -> dict:
    """Прошлое состояние наблюдателя: нужен, чтобы не повторять одно и то же."""
    if not STATE_PATH.exists():
        return {"positions": {}}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"positions": {}}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or 0.0, tz=timezone.utc).isoformat(timespec="seconds")


def _hours_since(iso: str | None, now: float) -> float | None:
    if not iso:
        return None
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max((now - when.timestamp()) / 3600.0, 0.0)


def bounds(position: dict) -> dict:
    """Границы полосы в цене котировки — те же единицы, что `price_quote`."""
    d0 = int(position.get("decimals0") or 18)
    d1 = int(position.get("decimals1") or 6)
    low = position.get("tick_lower")
    high = position.get("tick_upper")
    price = position.get("price_quote")
    return {
        "price": float(price) if price else None,
        "lower": price_in_quote(int(low), d0, d1) if low is not None else None,
        "upper": price_in_quote(int(high), d0, d1) if high is not None else None,
    }


def distances(position: dict) -> dict:
    """Расстояние от цены до границ полосы, в процентах цены.

    Знак сохраняем: положительное — цена внутри полосы до этой границы,
    отрицательное — цена уже за границей на столько процентов.
    """
    b = bounds(position)
    price, low, high = b["price"], b["lower"], b["upper"]
    out = {"price": price, "lower": low, "upper": high,
           "to_lower": None, "to_upper": None, "nearest": None, "nearest_pct": None}
    if not price:
        return out
    if low:
        out["to_lower"] = (price - low) / low * 100
    if high:
        out["to_upper"] = (high - price) / high * 100
    pairs = [(abs(v), side, v) for side, v in (("нижней", out["to_lower"]), ("верхней", out["to_upper"])) if v is not None]
    if pairs:
        _, side, value = min(pairs)
        out["nearest"], out["nearest_pct"] = side, value
    return out


def daily_fee_rate(records: list[dict], key: str) -> float | None:
    """Темп комиссий в день по истории замеров, $.

    Берём только пары замеров, где обе точки в диапазоне: во время простоя
    комиссии не капают, и такие отрезки занизили бы «нормальный» темп, из-за
    чего потеря выглядела бы меньше, чем она есть.
    """
    rows = [r for r in records
            if (r.get("key") or "").lower() == (key or "").lower()
            and r.get("in_range")
            and r.get("fees_usd") is not None
            and r.get("date")]
    rows.sort(key=lambda r: str(r["date"]))
    rates = []
    for prev, cur in list(zip(rows, rows[1:]))[-HISTORY_TAIL:]:
        try:
            days = (datetime.fromisoformat(str(cur["read_at"]))
                    - datetime.fromisoformat(str(prev["read_at"]))).total_seconds() / 86400.0
        except (KeyError, ValueError, TypeError):
            days = 0.0
        if days <= 0:
            continue
        delta = float(cur["fees_usd"]) - float(prev["fees_usd"])
        if delta > 0:
            rates.append(delta / days)
    if not rates:
        return None
    return sum(rates) / len(rates)


def watch(position: dict, records: list[dict] | None = None, *, near_pct: float = NEAR_PCT) -> dict:
    """Состояние одной позиции для наблюдателя."""
    d = distances(position)
    in_range = bool(position.get("in_range"))
    if not in_range:
        status = "вне диапазона"
    elif d["nearest_pct"] is not None and d["nearest_pct"] < near_pct:
        status = "у границы"
    else:
        status = "в диапазоне"
    key = position_key(position)
    return {
        "key": key,
        "venue": position.get("venue") or "Fables",
        "chain": position.get("chain") or "robinhood",
        "pair": position.get("pair") or "?",
        "label": f"{position.get('venue') or 'Fables'} {position.get('pair') or '?'}",
        "in_range": in_range,
        "status": status,
        "price": d["price"],
        "lower": d["lower"],
        "upper": d["upper"],
        "to_lower": d["to_lower"],
        "to_upper": d["to_upper"],
        "nearest": d["nearest"],
        "nearest_pct": d["nearest_pct"],
        "capital_usd": position.get("capital_usd") or 0.0,
        "rate_per_day": daily_fee_rate(records or [], str(key)),
    }


def all_positions(positions: list[dict], records: list[dict] | None = None) -> list[dict]:
    return [watch(p, records) for p in positions]


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:+.1f}%".replace("+", "+").replace(".", ",")


def _money(value: float | None) -> str:
    if value is None:
        return "—"
    if value >= 1:
        return f"${value:,.2f}".replace(",", " ")
    return f"${value:.4f}"


def message(alert: dict) -> str:
    """Строка в Telegram по одному событию наблюдателя."""
    who = f"{alert['venue']} {alert['pair']}"
    price = f"${alert['price']:,.0f}".replace(",", " ") if alert.get("price") else "—"
    band = "—"
    if alert.get("lower") and alert.get("upper"):
        band = (f"${alert['lower']:,.0f}–${alert['upper']:,.0f}").replace(",", " ")
    rate = alert.get("rate_per_day")
    tail = f" Темп был {_money(rate)}/день." if rate else ""

    kind = alert["kind"]
    if kind == "out":
        return (f"🚨 Позиция вне диапазона — {who}: цена {price}, полоса {band}. "
                f"Комиссии не капают.{tail} Границы выставлены тобой — нужно решение: "
                f"ждать возврата или переставить полосу.")
    if kind == "out_again":
        return (f"⏳ Всё ещё вне диапазона ({alert['hours_out']:.0f} ч) — {who}: цена {price}, "
                f"полоса {band}.{tail}")
    if kind == "near":
        side = alert.get("nearest") or "нижней"
        gap = _fmt_pct(alert.get("nearest_pct"))
        return (f"⚠️ Подошла к границе — {who}: до {side} границы {gap} "
                f"({price} против {band}).{tail} За границей комиссии встанут.")
    if kind == "back":
        return (f"✅ Вернулась в диапазон — {who}: цена {price}, полоса {band}. Комиссии снова капают.{tail}")
    return f"Изменение по позиции — {who}: {price}, полоса {band}."


def transitions(states: list[dict], prev: dict | None, now: float) -> list[dict]:
    """События к отправке: переходы состояния, которые случились с прошлой проверки.

    Молчание — норма: если ничего не изменилось, список пустой и в Telegram
    ничего не уходит. Пока позиция вне диапазона, раз в `REPEAT_H` часов
    напоминаем, что простой продолжается.
    """
    rules = prev.get("positions") if isinstance(prev, dict) else None
    rules = rules or {}
    out = []
    for state in states:
        was = rules.get(state["key"]) or {}
        was_status = was.get("status")
        fresh = {**state, "status": state["status"]}
        if state["status"] == "вне диапазона":
            if was_status != "вне диапазона":
                out.append({**fresh, "kind": "out"})
            else:
                hours = _hours_since(was.get("notified_at"), now)
                if hours is None or hours >= REPEAT_H:
                    out.append({**fresh, "kind": "out_again", "hours_out": hours or 0.0})
        elif state["status"] == "у границы":
            if was_status != "у границы":
                out.append({**fresh, "kind": "near"})
        else:
            if was_status == "вне диапазона":
                out.append({**fresh, "kind": "back"})
    return out


def state_of(states: list[dict], prev: dict | None, alerts: list[dict], now: float) -> dict:
    """Новое состояние файла: статусы плюс время последнего напоминания."""
    rules = dict((prev or {}).get("positions") or {})
    fired = {a["key"] for a in alerts}
    for state in states:
        was = dict(rules.get(state["key"]) or {})
        if state["key"] in fired:
            was["notified_at"] = _iso(now)
        if was.get("status") != state["status"]:
            was["since"] = _iso(now)
        was["status"] = state["status"]
        was["label"] = state["label"]
        was["nearest_pct"] = state["nearest_pct"]
        was["checked_at"] = _iso(now)
        rules[state["key"]] = was
    # позиции, которых больше нет, из файла убираем — иначе он растёт мусором
    live = {s["key"] for s in states}
    rules = {k: v for k, v in rules.items() if k in live}
    return {"positions": rules, "updated_at": _iso(now)}
