"""Вклад по активам: кто дал плюс, кто минус за период.

Формула на каждый токен:
    вклад = стоимость_сейчас − стоимость_в_начале − взносы_в_этот_токен

Количество в начале восстанавливается назад от текущего: из него вычитаются
операции из журнала взносов. Цены в начале — исторические закрытия CMC.
"""

from __future__ import annotations

from .benchmark import _price_at
from .flows import net_qty, net_usd


def attribute(
    df,
    flows: list[dict],
    start_day: str,
    closes: dict[int, dict[str, float]],
    base_total: float | None = None,
) -> list[dict]:
    """df — портфель из portfolio_snapshot (token, cmc_id, qty, price, value, cluster).

    base_total — стоимость портфеля в начале периода из истории. Если передана,
    стартовые стоимости масштабируются так, чтобы сумма совпала с ней: цены
    дневных закрытий CMC не совпадают с внутридневными ценами снимка.
    """
    rows: list[dict] = []
    for _, r in df.iterrows():
        token = str(r["token"])
        coin_id = int(r["cmc_id"])
        qty_now = float(r["qty"])
        price_now = float(r["price"])

        added_qty = net_qty(flows, token, start_day)
        qty_start = qty_now - added_qty

        start_price = _price_at(closes.get(coin_id, {}), start_day)
        if start_price is None:
            start_price = price_now

        value_start = max(qty_start, 0.0) * start_price
        value_now = qty_now * price_now
        deposit = net_usd(flows, token, start_day)

        rows.append(
            {
                "token": token,
                "cluster": r.get("cluster", ""),
                "value_start": value_start,
                "value_now": value_now,
                "deposit": deposit,
                "contrib": value_now - value_start - deposit,
                "qty_start": qty_start,
                "qty_now": qty_now,
                "price_start": start_price,
                "price_now": price_now,
            }
        )

    rows.sort(key=lambda x: x["contrib"], reverse=True)

    # Сверка с историей: масштабируем стартовые стоимости под фактическую сумму снимка.
    computed_start = sum(r["value_start"] for r in rows)
    if base_total and computed_start > 0:
        factor = base_total / computed_start
        for row in rows:
            row["value_start"] *= factor
            row["contrib"] = row["value_now"] - row["value_start"] - row["deposit"]
        rows.sort(key=lambda x: x["contrib"], reverse=True)

    return rows


def totals(rows: list[dict]) -> dict:
    """Суммы для контрольной сверки с изменением портфеля."""
    return {
        "value_start": sum(r["value_start"] for r in rows),
        "value_now": sum(r["value_now"] for r in rows),
        "deposit": sum(r["deposit"] for r in rows),
        "contrib": sum(r["contrib"] for r in rows),
    }