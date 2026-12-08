"""Прирост количества и средней цены по активам за отчётный период.

Зачем: отчёт по портфелю отвечает на вопрос «сколько заработал», а этот блок —
на вопрос «что я делал руками»: сколько токена докупил, какую долю запаса это
составляет и как докупки сдвинули среднюю цену входа.

Количество на начало периода восстанавливается назад от текущего: из него
вычитаются операции из журнала (data/flows.json). Средняя цена на начало —
из текущей средней (COST_BASIS) минус деньги, вложенные в докупки.
"""

from __future__ import annotations

from .flows import net_qty, net_usd


def asset_growth(
    df,
    flows: list[dict],
    start_day: str,
    basis: dict[str, dict] | None = None,
    tokens: tuple[str, ...] | None = None,
) -> list[dict]:
    """df — портфель из portfolio_snapshot (token, qty, price, ...).

    tokens — какие активы показывать; по умолчанию все, где были операции
    или есть себестоимость.
    """
    basis = basis or {}
    rows: list[dict] = []

    for _, r in df.iterrows():
        token = str(r["token"])
        if tokens and token not in tokens:
            continue

        qty_now = float(r["qty"])
        price_now = float(r["price"])
        added_qty = net_qty(flows, token, start_day)
        added_usd = net_usd(flows, token, start_day)

        base = basis.get(token) or {}
        avg_now = base.get("avg")
        # База учёта может отличаться от он-чейн количества (например, ETH-часть
        # включает wstETH, а средняя ведётся на своём числе монет): среднюю цену
        # считаем на базовом количестве, чтобы не смешивать две разные базы.
        basis_qty = float(base.get("qty") or qty_now)

        if abs(added_qty) < 1e-12 and avg_now is None:
            continue

        qty_start = qty_now - added_qty

        # Средняя цена на начало периода: текущая база минус деньги докупок.
        avg_start = None
        if avg_now and basis_qty > 0:
            start_qty = basis_qty - added_qty
            if start_qty > 0:
                avg_start = (avg_now * basis_qty - added_usd) / start_qty

        rows.append(
            {
                "token": token,
                "qty_start": qty_start,
                "qty_now": qty_now,
                "qty_added": added_qty,
                "usd_added": added_usd,
                # доля прироста к прежнему объёму и к текущему запасу
                "added_pct_of_start": (added_qty / qty_start * 100) if qty_start else None,
                "added_pct_of_now": (added_qty / qty_now * 100) if qty_now else None,
                # цена, по которой шли докупки за период
                "buy_avg": (added_usd / added_qty) if abs(added_qty) > 1e-12 else None,
                "avg_start": avg_start,
                "avg_now": avg_now,
                "avg_delta": (avg_now - avg_start) if (avg_now and avg_start) else None,
                "avg_delta_pct": (
                    (avg_now - avg_start) / avg_start * 100 if (avg_now and avg_start) else None
                ),
                "price_now": price_now,
            }
        )

    rows.sort(key=lambda x: abs(x["usd_added"]), reverse=True)
    return rows


def fmt_qty(value: float) -> str:
    """Количество без хвостовых нулей: 0,0038182 BTC / 1,5737 ETH."""
    text = f"{value:,.6f}".rstrip("0").rstrip(".")
    return text.replace(",", " ")


def fmt_money(value: float, sign: bool = False) -> str:
    return f"{value:+,.2f}" if sign else f"{value:,.2f}"
