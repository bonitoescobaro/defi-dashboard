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
накапливаются полем — они входят в стоимость LP, а vfat их ещё и реинвестирует.
Поэтому доход считаем как **прирост стоимости вклада** от первого замера
(якорь в `data/amm_positions.json`). Для пары стейблов это честно: цена ног почти
не двигается, и рост = комиссии плюс реинвестированные награды. Для волатильной
пары такой прирост включал бы и движение цены — там это неверно, и в подписи
надо говорить отдельно.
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
    return pools, reason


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
        # Прирост вклада с момента якоря: у классического AMM комиссии иначе не
        # видны — они внутри LP, а vfat их ещё и реинвестирует.
        base_value = anchor.get("value_usd")
        growth = (capital - float(base_value)) if base_value is not None else 0.0
        re_anchor = False
        if base_value and abs(growth) > JUMP_LIMIT * abs(float(base_value)):
            # Скачок вклада — это депозит или вывод, а не заработок. Считать его
            # комиссиями значит показать «доход» в сотни процентов годовых там,
            # где человек просто донёс денег. Якорь переносим на текущую сумму.
            growth, re_anchor = 0.0, True
        fees = max(0.0, growth)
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
            "note": ("вклад изменился — якорь перенесён, этот интервал не считается доходом"
                     if re_anchor else
                     "LP держит протокол: комиссии внутри LP, отдельного счётчика нет"),
        })
        if re_anchor:
            rows[-1]["re_anchor_usd"] = capital

    rows.sort(key=lambda r: -r["capital_usd"])
    return {"live": rows, "reason": reason,
            "read_at": now.isoformat(timespec="seconds")}


def refresh_anchors(rows: list[dict], anchors: dict | None = None) -> dict:
    """Поставить якорь новым позициям. Существующие не трогаем: иначе рост обнулится."""
    anchors = load_anchors() if anchors is None else dict(anchors)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in rows:
        if row.get("re_anchor_usd") is not None:
            anchors[row["key"]] = {"seen_at": stamp, "value_usd": row["re_anchor_usd"]}
        elif row["key"] not in anchors:
            anchors[row["key"]] = {"seen_at": stamp, "value_usd": row["capital_usd"]}
    return anchors