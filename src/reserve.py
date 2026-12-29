"""Резерв стейблов: где лежат деньги и сколько их.

Резерв — это стейблы, которые Сергей держит как запас: свободные в кошельках и
поставленные в лендинг-протоколы (Aave, HyperLend и подобные). Стейблы, лежащие
капиталом пула (Aerodrome), в предикшн-рынках (Polymarket) или невыведенными
наградами, резервом не являются: это чужая по смыслу строка — капитал стратегии,
ставка или незабранный доход.

Смысл модуля — одно определение резерва на дашборд и на недельный обзор CGS.
Раньше резерв считался по ручному числу в `config.py`, и отчёт показывал $582
недобора там, где в портфеле не было ни строки: числа жили отдельно от денег.
"""

from __future__ import annotations

# Стейблкоины, которые считаем резервом. EURC не здесь: это не долларовый стейбл,
# а валютная позиция, и её курс к доллару двигается.
STABLE_SYMBOLS = ("USDC", "USDT", "USDT0", "DAI", "USDS", "USDE", "AUSD", "FRAX", "TUSD")

# Протоколы, поставленное в которые остаётся резервом: это лендинг, деньги
# возвращаются выводом (с оговоркой про залог — её пишем в подписи).
LENDING_PROTOCOLS = ("aave", "hyperlend", "lendle", "compound", "spark", "morpho", "euler", "radiant")

# Из чего резерв собирается: кошелёк и поставленное. Награды (reward) и стейки
# (staked) — не резерв: первое не забрано, второе выводится по правилам протокола.
RESERVE_KINDS = ("wallet", "deposit")


def _where(item: dict) -> str:
    """«свободные» · «в протоколе» · «не резерв» — по месту хранения."""
    protocol = str(item.get("protocol") or "").strip().lower()
    kind = str(item.get("kind") or "").strip().lower()
    if kind not in RESERVE_KINDS:
        return "не резерв"
    if protocol in ("кошелёк", "кошелек", "wallet", ""):
        return "свободные"
    if any(protocol.startswith(p) for p in LENDING_PROTOCOLS):
        return "в протоколе"
    return "не резерв"


def reserve(bal: dict) -> dict:
    """Резерв по он-чейн срезу: свободные, в протоколах и всё, что не резерв.

    Возвращает суммы и построчную разбивку, чтобы блок в дашборде мог показать
    не только итог, но и откуда он взялся.
    """
    items: list[dict] = []
    free = protocol = other = 0.0
    for symbol in STABLE_SYMBOLS:
        group = (bal.get("groups") or {}).get(symbol) or {}
        for item in group.get("items") or []:
            usd = float(item.get("usd") or 0.0)
            where = _where(item)
            row = {
                "symbol": symbol,
                "qty": float(item.get("qty") or 0.0),
                "usd": usd,
                "where": where,
                "protocol": item.get("protocol") or "",
                "chain": item.get("chain") or "",
                "kind": item.get("kind") or "",
            }
            items.append(row)
            if where == "свободные":
                free += usd
            elif where == "в протоколе":
                protocol += usd
            else:
                other += usd
    return {
        "total_usd": free + protocol,
        "free_usd": free,
        "protocol_usd": protocol,
        "other_usd": other,
        "items": [i for i in items if i["where"] != "не резерв" and i["usd"] > 0],
        "other_items": [i for i in items if i["where"] == "не резерв" and i["usd"] > 0.5],
    }


def status(reserve_usd: float, equity_usd: float | None,
           norm: tuple[float, float] = (10.0, 20.0)) -> dict:
    """Доля резерва от собственного капитала и недобор до нижней нормы.

    Норму берём в процентах: 10–20% по регламенту CGS. Считаем от собственного
    капитала (рыночная стоимость минус долг), потому что стейбл-долг уже вычтен
    там: вычитать его ещё раз из резерва значило бы посчитать долг дважды.
    """
    low, high = norm
    if not equity_usd or equity_usd <= 0:
        return {"share_pct": None, "low": low, "high": high, "shortfall_usd": None,
                "norm_reached": False, "over": False}
    share = reserve_usd / equity_usd * 100
    return {
        "share_pct": share,
        "low": low,
        "high": high,
        "shortfall_usd": max(equity_usd * low / 100 - reserve_usd, 0.0),
        "norm_reached": share >= low,
        "over": share > high,
    }
