"""LP-позиции, которые держит не кошелёк, а протокол (vfat → Aerodrome и подобное).

Почему отдельный модуль. Uniswap V3 и Aerodrome Slipstream читаются напрямую:
позиция — NFT на кошельке, комиссии лежат в пуле и считаются по feeGrowthInside
(`src/cl.py`). Но агрегатор вроде vfat делает иначе: он сам держит LP, а Сергею
выдаёт вклад в своём хранилище. NFT на кошельке нет — значит `cl.py` такую
позицию не найдёт никогда, сколько бы ни перебирал токены менеджера позиций.

Где её видно: у Zerion позиция приходит с полем `pool_address` (адрес хранилища
или пула) и `position_type` deposit/reward. Оттуда берём стоимость и награды,
и группируем по `pool_address`, чтобы две ноги одной позиции (EURC и USDC) не
превратились в две строки таблицы.

Чего не видно: отдельного счётчика комиссий. У классического AMM комиссии не
накапливаются полем — они входят в количество токенов в пуле, а vfat их ещё и
реинвестирует. Поэтому доход считаем **по прибавке токенов** от якоря
(`data/amm_positions.json`): `Σ (кол-во сейчас − кол-во на якоре) × текущая цена`.

Почему не по стоимости вклада. Первая версия считала прирост стоимости — и на
паре EURC/USDC это оказалось неверно: EURC не стейбл в долларах, недельный ход
курса перебивает сами комиссии, и «доход» начинал рассказывать про евро. На
примере: вклад $5, курс EURC ушёл 1,074 → 1,0675, стоимость упала до $4,99 —
прирост отрицательный, комиссии обнулены, хотя они капали. Прибавка токенов от
курса не зависит: комиссии приходят именно новыми EURC и USDC.

Остаточная погрешность — дрейф состава LP (непостоянные потери): при движении
цены ноги меняются не только от комиссий. Для пары такой стабильности и таких
объёмов это на порядок меньше курсового эффекта, но на волатильной паре способ
надо пересматривать.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import zerion

ANCHORS = Path(__file__).resolve().parent.parent / "data" / "amm_positions.json"

# Протоколы, позиции которых держат LP за пользователя. Агрегатор vfat работает
# поверх Aerodrome; сюда же попадут будущие хранилища — имя площадки берём из
# Zerion, а не угадываем.
VENUE_SUFFIX = "LP в протоколе"

PAIR_RE = re.compile(r"([A-Z0-9]{2,10})\s*[/-]\s*([A-Z0-9]{2,10})")

# Виды позиций Zerion, которые считаем одной LP-позицией и наградой к ней.
DEPOSIT_TYPES = ("deposit", "stake", "staked")
REWARD_TYPES = ("reward",)

# Минимальный возраст позиции, с которого годовая доходность имеет смысл.
# Замер делается раз в сутки, и делить суточный доход на 0,2 часа нельзя: на
# свежем якоре это даёт «177% годовых» из-за одного цента комиссий.
MIN_APR_DAYS = 1.0

# Насколько вклад может измениться между замерами и остаться «заработком».
# Больше — значит депозит или вывод: у стейбл-пары доход за сутки не бывает 25%
# от вклада, а вот донести четверть суммы — обычное дело.
JUMP_LIMIT = 0.25

# Модули Zerion, которые и есть LP. Всё прочее (`lending`, `locked`, `staked`,
# `yield`, `vesting`, `rewards`) — не пул: лендинг, заблокированный токен, вклад
# под управлением. Без этого фильтра в таблицу фарма попадали Aave, HyperLend,
# GMX и Convex, то есть весь портфель, а не LP-позиции.
LP_MODULES = ("liquidity_pool", "farming")


def _pair_from_name(name: str) -> tuple[str, str]:
    match = PAIR_RE.search(name or "")
    return (match.group(1), match.group(2)) if match else ("", "")


def _venue_of(protocol: str) -> str:
    name = str(protocol or "")
    if "aero" in name.lower():
        return f"Aerodrome ({VENUE_SUFFIX})"
    return f"{name} ({VENUE_SUFFIX})" if name else VENUE_SUFFIX


def load_anchors() -> dict:
    try:
        data = json.loads(ANCHORS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_anchors(anchors: dict) -> None:
    ANCHORS.parent.mkdir(parents=True, exist_ok=True)
    ANCHORS.write_text(json.dumps(anchors, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")


def _collect(addresses: list[str], known_pools=()) -> tuple[dict, str]:
    """Сырые LP-позиции с `pool_address`, сгруппированные по хранилищу.

    `known_pools` — пулы, которые уже читает `src/cl.py` как NFT: иначе одна и та
    же позиция придёт дважды (один раз из контракта, второй — из индексатора).
    """
    pools: dict[str, dict] = {}
    reason = ""
    skip = {str(p).lower() for p in known_pools}
    for address in addresses or []:
        try:
            payload = zerion._call(
                f"/wallets/{address}/positions/?filter[positions]=only_complex"
                "&currency=usd&page[size]=200")
        except Exception as exc:  # индексатор внешний — сбой не должен ронять блок
            reason = f"{type(exc).__name__}: {exc}"[:160]
            continue
        for item in payload.get("data") or []:
            attr = item.get("attributes") or {}
            pool = str(attr.get("pool_address") or "")
            if not pool:
                continue
            if str(attr.get("protocol_module") or "") not in LP_MODULES:
                continue
            if pool.lower() in skip:
                continue
            chain = (((item.get("relationships") or {}).get("chain") or {})
                     .get("data") or {}).get("id") or ""
            key = f"{chain}:pool:{pool.lower()}"
            slot = pools.setdefault(key, {
                "key": key, "chain": chain, "pool": pool.lower(),
                "protocol": str(attr.get("protocol") or ""),
                "name": str(attr.get("name") or ""),
                "usd": 0.0, "rewards_usd": 0.0, "symbols": set(),
                "legs": {}, "prices": {},
            })
            value = float(attr.get("value") or 0.0)
            kind = str(attr.get("position_type") or "")
            if kind in REWARD_TYPES:
                slot["rewards_usd"] += value
            elif kind in DEPOSIT_TYPES or not kind:
                slot["usd"] += value
                symbol = str((attr.get("fungible_info") or {}).get("symbol") or "")
                if symbol:
                    slot["symbols"].add(symbol)
                    # Количества ног нужны для честного дохода: комиссии в пуле
                    # накапливаются как новые токены, а не как рост стоимости.
                    amount = float((attr.get("quantity") or {}).get("float") or 0.0)
                    slot["legs"][symbol] = slot["legs"].get(symbol, 0.0) + amount
                    if amount > 0:
                        slot["prices"][symbol] = value / amount
    return pools, reason


def _income_from_quantities(slot: dict, anchor_legs: dict) -> tuple[float, bool]:
    """Доход по количеству токенов и признак «вклад изменился».

    Считаем, сколько токенов прибавилось, и оцениваем прибавку по текущим ценам:
    `Σ (кол-во сейчас − кол-во на якоре) × цена`. Так из дохода выпадает движение
    курса валюты пула — иначе у пары с недолларовой ногой (EURC/USDC) недельный
    ход курса перебивает сами комиссии и картина получается про евро, а не про пул.

    Второе возвращаемое значение — вклад изменили (депозит или вывод): донести
    четверть суммы обычное дело, а комиссии за сутки четвертью вклада не бывают.
    """
    income = 0.0
    changed = False
    for symbol, qty_now in slot["legs"].items():
        qty_prev = float(anchor_legs.get(symbol) or 0.0)
        if qty_prev <= 0:
            changed = True                    # новая нога — это внос, не доход
        elif abs(qty_now - qty_prev) > JUMP_LIMIT * qty_prev:
            changed = True
        price = float(slot["prices"].get(symbol) or 0.0)
        income += (qty_now - qty_prev) * price
    for symbol, qty_prev in anchor_legs.items():
        if symbol not in slot["legs"] and float(qty_prev or 0) > 0:
            changed = True                    # нога исчезла — вывод
    return (0.0 if changed else income), changed


def positions(addresses: list[str], *, min_usd: float = 0.5,
              anchors: dict | None = None, known_pools=()) -> dict:
    """Позиции в протокольных хранилищах в том же виде, что даёт `src/cl.py`."""
    anchors = load_anchors() if anchors is None else anchors
    pools, reason = _collect(addresses, known_pools)
    now = datetime.now(timezone.utc)
    rows: list[dict] = []

    for key, slot in pools.items():
        capital = round(slot["usd"], 6)
        if capital < min_usd:
            continue
        # Один токен на входе — это не пул, а вклад или стейк под другим именем.
        if len(slot["symbols"]) < 2:
            continue
        base, quote = _pair_from_name(slot["name"])
        anchor = anchors.get(key) or {}
        try:
            seen_at = datetime.fromisoformat(str(anchor.get("seen_at")))
            if seen_at.tzinfo is None:
                seen_at = seen_at.replace(tzinfo=timezone.utc)
            days = max(0.0, (now - seen_at).total_seconds() / 86400.0)
        except (TypeError, ValueError):
            days = 0.0
        # Доход считаем по количеству токенов, а не по стоимости вклада: у пары с
        # недолларовой ногой (EURC/USDC) курс валюты в приросте стоимости сильнее
        # самих комиссий, и картина получалась бы про евро, а не про пул.
        anchor_legs = anchor.get("legs")
        if not isinstance(anchor_legs, dict) or not anchor_legs:
            # Старый якорь (только сумма) или позиция без якоря: считать нечего —
            # отсчёт начинается с этого замера, способ счёта изменился.
            income, re_anchor = 0.0, True
        else:
            income, re_anchor = _income_from_quantities(slot, anchor_legs)
        fees = max(0.0, income)
        rows.append({
            "key": key,
            "venue": _venue_of(slot["protocol"]),
            "chain": slot["chain"],
            "kind": "amm",
            "pair": f"{base}/{quote}" if base and quote else (slot["name"] or "LP"),
            "range_id": slot["pool"],
            "status": "полный диапазон",
            "in_range": True,
            "closed": False,
            "days": days,
            "capital_usd": capital,
            "fees_usd": fees,
            "claimed_usd": 0.0,
            "unclaimed_usd": round(slot["rewards_usd"], 6),
            # Прочерк вместо нуля или сотен процентов: «ещё нечего считать» — это
            # не «доходность 0%», а свежий якорь — не «177% годовых».
            "apr_pct": (None if (re_anchor or fees <= 0 or days < MIN_APR_DAYS)
                        else fees / capital / days * 365 * 100
                        if capital > 0 else None),
            "share_of_active_pct": 0.0,
            "base_symbol": base,
            "quote_symbol": quote,
            "amount0": 0.0,
            "amount1": 0.0,
            "claim_fee_bps": 0,
            "legs": {s: round(q, 10) for s, q in slot["legs"].items()},
            "note": ("вклад изменился — якорь перенесён, этот интервал не считается доходом"
                     if re_anchor else
                     "LP держит протокол: комиссии внутри LP, доход — по прибавке токенов"),
        })
        if re_anchor:
            rows[-1]["re_anchor_usd"] = capital

    rows.sort(key=lambda r: -r["capital_usd"])
    return {"live": rows, "reason": reason,
            "read_at": now.isoformat(timespec="seconds")}


def refresh_anchors(rows: list[dict], anchors: dict | None = None) -> dict:
    """Поставить якорь новым позициям и перенести его тем, у кого изменился вклад.

    Якорь хранит **количества токенов** (`legs`): доход считается прибавкой
    токенов, и цена ноги в него не входит. Существующий якорь не трогаем — иначе
    рост обнулится при каждом замере; исключение — вклад изменили (депозит или
    вывод) и старый формат якоря без количеств: тогда отсчёт начинается заново.
    """
    anchors = load_anchors() if anchors is None else dict(anchors)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in rows:
        key = row["key"]
        legs = row.get("legs") or {}
        stored = anchors.get(key)
        outdated = not isinstance(stored, dict) or not isinstance(stored.get("legs"), dict)
        if row.get("re_anchor_usd") is not None or stored is None or outdated:
            anchors[key] = {"seen_at": stamp, "legs": dict(legs)}
    return anchors