"""Источники данных.

Сейчас только тестовый набор из config.py. Сюда же подключаются реальные источники:
- CoinMarketCap / CoinGecko API — цены и количества;
- Fables PoolStats — доходность пула фарма;
- Aave v3 subgraph (Arbitrum) — залог, долг и health factor;
- RPC-вызовы — балансы кошелька.
"""

from __future__ import annotations

import pandas as pd

from .config import PORTFOLIO
from .reserve import STABLE_SYMBOLS
from .reserve import reserve as stable_reserve
from .prices import get_quotes_by_ids
from .zerion import age_hours as balances_age_hours
from .zerion import load as load_balances


def balances_are_fresh() -> bool:
    """Есть ли он-чейн срез. Устаревший срез лучше ручных количеств: страница
    показывает возраст среза и просит обновить, но не откатывается к базе,
    которая заведомо расходится с сетью."""
    return balances_age_hours() is not None


def load_portfolio() -> pd.DataFrame:
    """Портфель как DataFrame: token, cluster, chain, cmc_id, qty, value.

    qty — количество монет, value — стоимость на момент снимка (запасной вариант,
    если цену получить не удалось).
    """
    df = pd.DataFrame(
        PORTFOLIO, columns=["token", "cluster", "chain", "cmc_id", "qty", "value"]
    )
    return df


def portfolio_snapshot() -> tuple[pd.DataFrame, float, str | None, str | None]:
    """Портфель, пересчитанный по живым ценам CoinMarketCap.

    Количества берутся из он-чейн среза (data/balances.json, Zerion), если он
    свежий: usd-стоимость позиции делится на цену CMC → «эквивалентное»
    количество (так wstETH попадает в ETH). Для активов, которых Zerion не
    видит (Solana/Starknet/Aptos), остаётся ручное количество из config.py.

    Возвращает (df, total, метка_времени_UTC, ошибка).
    """
    df = load_portfolio()
    quotes, err = get_quotes_by_ids([int(x) for x in df["cmc_id"].tolist() if int(x) > 0])

    prices, changes, stamps = [], [], []
    for _, row in df.iterrows():
        q = quotes.get(int(row["cmc_id"])) if int(row["cmc_id"]) > 0 else None
        if q:
            prices.append(q["price"])
            changes.append(q["change_24h"])
            stamps.append(q["updated"])
        else:
            qty = float(row["qty"]) or 1.0
            prices.append(float(row["value"]) / qty)
            changes.append(0.0)
            stamps.append(None)

    df = df.assign(price=prices, change_24h=changes, source="вручную")

    # --- он-чейн количества из Zerion -------------------------------------
    if balances_are_fresh():
        bal = load_balances()
        stables = stable_reserve(bal)
        for idx, row in df.iterrows():
            price = float(row["price"])
            if str(row["token"]) in STABLE_SYMBOLS:
                # Стейблы берём не из всей группы, а из резерва: в группе USDC
                # лежит ещё и капитал пула Aerodrome (~$218), который уже учтён
                # фарм-позицией. Вторая строка на те же деньги — двойной счёт.
                if stables["total_usd"] > 0 and price > 0:
                    df.at[idx, "qty"] = stables["total_usd"] / price
                    df.at[idx, "source"] = "он-чейн (резерв)"
                continue
            group = (bal.get("groups") or {}).get(str(row["token"]))
            # мелочь (пара долларов) не должна перебивать ручное количество:
            # Zerion может не видеть токен по этим адресам, но он у Сергея есть
            if not group or price <= 0 or float(group.get("usd") or 0) < 5:
                continue
            df.at[idx, "qty"] = float(group["usd"]) / price
            df.at[idx, "source"] = "он-чейн"

        extras = [
            {
                "token": f"{e['symbol']} ({e['protocol']})",
                "cluster": "DeFi-позиции",
                "chain": e.get("chain", ""),
                "cmc_id": 0,
                "qty": float(e["qty"]),
                "value": float(e["usd"]),
                "price": float(e["usd"]) / float(e["qty"]) if float(e["qty"]) else float(e["usd"]),
                "change_24h": 0.0,
                "source": "он-чейн",
            }
            for e in (bal.get("extras") or [])
            if float(e["usd"]) > 0 and float(e["qty"]) > 0
        ]
        if extras:
            df = pd.concat([df, pd.DataFrame(extras)], ignore_index=True)

    df["value"] = df["qty"] * df["price"]
    total = float(df["value"].sum())
    stamp = next((s for s in stamps if s), None)
    return df, total, stamp, err


def load_positions_from_csv(path: str) -> pd.DataFrame:
    """Читает позиции из CSV с колонками token,cluster,chain,value.

    Удобно, если портфель ведётся вручную в таблице.
    """
    df = pd.read_csv(path)
    required = {"token", "cluster", "chain", "value"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"В CSV нет колонок: {', '.join(sorted(missing))}")
    return df[["token", "cluster", "chain", "value"]]