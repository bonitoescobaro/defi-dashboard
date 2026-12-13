"""Доходность пула фарма: число приходит с сети.

Раньше доходность фарма была вписана руками в config.py, и это было неверно
дважды: 11% из конфига против 295% живого значения пула по данным DeFiLlama,
причём вся та доходность — эмиссия токена-награды. Считаем только комиссионную
часть: она обеспечена оборотом пула и не обнуляется решением протокола.

Что откуда:
- Fables PoolStats (``www.fables.fi/api/gw/PoolStats``) — TVL, активный TVL,
  объёмы, комиссии и ``aprPct`` по каждому пулу. ``aprPct`` — это комиссии за
  30 дней, приведённые к году и поделённые на весь TVL пула (проверено
  13.12.2026: пересчёт по истории дал 70,2% против 70,5% в ответе).
- идентификатор пула — из реестра самого сайта (Uniswap v4 pool id);
- пара токенов — из позиций кошелька в Zerion, чтобы не угадывать.

Правила, которые нельзя терять:
- сеть молчит → возвращаем None и НЕ выдумываем число; вызывающий код
  подставляет ручное значение с явной меткой (см. :func:`resolve`);
- эмиссия в расчёт не идёт вообще: на экране только комиссии;
- ставка займа и карри из модуля убраны вместе с блоком карри в дашборде.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone

from .config import RATES

POOL_STATS_URL = "https://www.fables.fi/api/gw/PoolStats"
POOL_HISTORY_URL = "https://www.fables.fi/api/gw/PoolVolumeLifetime"
FARM_PROJECT = "fables"

# Реестр пулов Fables: пара токенов → Uniswap v4 pool id.
# Взят из бандла сайта (запись slug "eth": база ETH, цитата USDG, комиссия
# 450 ppm, хук 0x06a889870C8f83640D6816319f72e2aA579b6080).
FABLES_POOLS: dict[frozenset, str] = {
    frozenset({"ETH", "USDG"}): "0xbac3aa3b91584a53a579b3c999a56756e954e59247e497bad1d25a4334bde551",
}

_POOL_LABELS = {
    "0xbac3aa3b91584a53a579b3c999a56756e954e59247e497bad1d25a4334bde551": "ETH/USDG",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def fetch_pool_stats(*, opener=None, timeout: int = 45, tries: int = 3) -> dict:
    """Статистика всех пулов Fables. Кидает RuntimeError, если не получилось."""
    last = "нет попыток"
    for attempt in range(tries):
        try:
            if opener is not None:
                payload = opener(POOL_STATS_URL, timeout)
            else:
                request = urllib.request.Request(
                    POOL_STATS_URL,
                    headers={"accept": "application/json", "User-Agent": "Mozilla/5.0"},
                )
                with urllib.request.urlopen(request, timeout=timeout) as resp:
                    payload = json.load(resp)
            pools = payload.get("pools")
            if not isinstance(pools, dict):
                raise ValueError("ответ без списка пулов")
            return pools
        except Exception as exc:  # таймаут, 5xx, битый JSON
            last = f"{type(exc).__name__}: {exc}"[:160]
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
    raise RuntimeError(f"Fables PoolStats недоступен: {last}")


def pool_id_for_pair(pair: tuple[str, str] | None) -> str | None:
    """Идентификатор пула по паре токенов. None, если такой пары нет в реестре."""
    if not pair or len(pair) < 2:
        return None
    return FABLES_POOLS.get(frozenset(str(t).upper() for t in pair if t))


def farm_pairs_from_positions(rows: list[dict]) -> list[tuple[str, str]]:
    """Пары токенов фарма по позициям кошелька: депозиты протокола Fables."""
    tokens: list[str] = []
    for row in rows:
        if FARM_PROJECT not in str(row.get("protocol", "")).lower():
            continue
        if str(row.get("kind", "")) == "reward":  # награды — не состав пула
            continue
        symbol = str(row.get("symbol", "")).strip()
        if symbol:
            tokens.append(symbol)
    unique = sorted({t.upper() for t in tokens})
    if len(unique) < 2:
        return []
    return [(unique[0], unique[1])]


def read_fables_fee_apy(
    pair: tuple[str, str] | None,
    *,
    stats: dict | None = None,
) -> dict | None:
    """Комиссионная доходность пула Fables. None, если пула или ответа нет.

    ``stats`` подменяется в тестах: словарь «pool id → запись PoolStats».
    """
    pool_id = pool_id_for_pair(pair)
    if pool_id is None:
        return None
    pools = stats if stats is not None else fetch_pool_stats()
    entry = pools.get(pool_id)
    if not isinstance(entry, dict):
        return None
    fee_apy = _as_float(entry.get("aprPct"))
    if fee_apy is None:
        return None
    tvl = _as_float(entry.get("tvlUsd"))
    active = _as_float(entry.get("activeTvlUsd"))
    active_share = (active / tvl * 100) if (tvl and active and tvl > 0) else None
    label = _POOL_LABELS.get(pool_id, "/".join(pair) if pair else pool_id[:10])
    return {
        "pool_id": pool_id,
        "symbol": label,
        "fee_apy_pct": fee_apy,
        "tvl_usd": tvl,
        "active_tvl_usd": active,
        "active_share_pct": active_share,
        "volume_usd": _as_float(entry.get("volumeUsd")),
        "volume30d_usd": _as_float(entry.get("volume30dUsd")),
        "fees_usd": _as_float(entry.get("feesUsd")),
        "source": f"Fables PoolStats: {label} ({pool_id[:10]}…)",
        "read_at": _now(),
    }


def fetch_pool_history(*, opener=None, timeout: int = 45, tries: int = 3) -> dict:
    """Дневная история пулов Fables: pool id → [[время, объём, комиссии], …]."""
    last = "нет попыток"
    for attempt in range(tries):
        try:
            if opener is not None:
                payload = opener(POOL_HISTORY_URL, timeout)
            else:
                request = urllib.request.Request(
                    POOL_HISTORY_URL,
                    headers={"accept": "application/json", "User-Agent": "Mozilla/5.0"},
                )
                with urllib.request.urlopen(request, timeout=timeout) as resp:
                    payload = json.load(resp)
            pools = payload.get("pools")
            if not isinstance(pools, dict):
                raise ValueError("ответ без истории пулов")
            return pools
        except Exception as exc:
            last = f"{type(exc).__name__}: {exc}"[:160]
            if attempt < tries - 1:
                time.sleep(2 + attempt * 2)
    raise RuntimeError(f"история комиссий Fables недоступна: {last}")


def mean_daily_fees(points, days: int = 30) -> float | None:
    """Средние комиссии пула за сутки по последним полным суткам.

    Последняя точка — текущие неполные сутки, в расчёт она не идёт: иначе
    среднее поедет вниз тем сильнее, чем раньше смотришь дашборд. Одно
    случайное сутки тоже не берём — разброс по дням кратный.
    """
    if isinstance(points, dict):  # сайт отдаёт запись пула как {"points": [...]}
        points = points.get("points")
    if not isinstance(points, list) or len(points) < 2:
        return None
    fees = [
        _as_float(p[2])
        for p in points[:-1][-days:]
        if isinstance(p, (list, tuple)) and len(p) > 2
    ]
    clean = [f for f in fees if f is not None]
    if not clean:
        return None
    return sum(clean) / len(clean)


def my_farm_position(
    rows: list[dict],
    farm: dict | None,
    daily_fees_usd: float | None,
) -> dict | None:
    """Моя позиция в пуле фарма и оценка дохода от комиссий.

    Доля считается от активного TVL: комиссии получает только та ликвидность,
    что лежит в диапазоне. Значит оценка верна, пока позиция в диапазоне;
    вышла за полосу — начисление встаёт и доход нулевой. Это не оговорка для
    красоты, а разница в разы, поэтому условие живёт рядом с числом.
    """
    parts: dict[str, float] = {}
    for row in rows:
        if FARM_PROJECT not in str(row.get("protocol", "")).lower():
            continue
        if str(row.get("kind", "")) == "reward":  # награды — не тело позиции
            continue
        usd = _as_float(row.get("usd")) or 0.0
        if usd <= 0:
            continue
        symbol = str(row.get("symbol", "")).strip() or "?"
        parts[symbol] = parts.get(symbol, 0.0) + usd
    total = sum(parts.values())
    if total <= 0:
        return None

    active = _as_float(farm.get("active_tvl_usd")) if farm else None
    share_pct = (total / active * 100) if (active and active > 0) else None
    daily = (
        daily_fees_usd * total / active
        if (daily_fees_usd is not None and active and active > 0)
        else None
    )
    return {
        "parts": parts,
        "total_usd": total,
        "share_of_active_pct": share_pct,
        "daily_usd": daily,
        "monthly_usd": (daily * 30) if daily is not None else None,
        "annual_usd": (daily * 365) if daily is not None else None,
    }


def resolve(
    live: dict | None,
    manual_value: float,
    *,
    manual_label: str = "вручную из config.py",
) -> dict:
    """Что показывать в поле: живое число с источником или ручное с меткой.

    Возвращает словарь: value, label (``сеть`` / ``вручную``), detail,
    read_at, flags. Сеть молчит → value = manual_value и явная метка, пустых
    полей не остаётся.
    """
    value = live.get("fee_apy_pct") if live else None
    if value is None:
        return {
            "value": float(manual_value),
            "label": "вручную",
            "detail": manual_label,
            "read_at": None,
            "flags": ["источник не ответил"],
        }
    flags: list[str] = []
    share = live.get("active_share_pct")
    if share is not None:
        flags.append(f"в диапазоне {share:.0f}% TVL")
    return {
        "value": float(value),
        "label": "сеть",
        "detail": live.get("source", ""),
        "read_at": live.get("read_at"),
        "flags": flags,
    }


def age_hours(read_at: str | None) -> float | None:
    """Сколько часов назад прочитано значение."""
    if not read_at:
        return None
    try:
        when = datetime.fromisoformat(read_at)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() / 3600


def snapshot(addresses: list[str] | None = None) -> dict:
    """Доходность фарма с сети.

    Пару токенов сначала ищем у кошелька, и только если её там нет — берём
    запасную из config.py, помечая это отдельно. Любой сбой — это None и
    причина в farm_reason, а не выдуманное число.
    """
    farm: dict | None = None
    position: dict | None = None
    daily_fees: float | None = None
    reason = ""
    pairs: list[tuple[str, str]] = []
    pair_source = "запасная пара из config.py"
    rows: list[dict] = []
    try:
        if addresses:
            from .zerion import _position_rows

            for address in addresses:
                try:
                    rows.extend(_position_rows(address))
                except Exception:
                    continue
            pairs = farm_pairs_from_positions(rows)
            if pairs:
                pair_source = "пара из позиций кошелька"
        if not pairs:
            fallback = tuple(RATES["fallback_pair"])
            pairs = [(str(fallback[0]), str(fallback[1]))]
            pair_source = "запасная пара из config.py"
        farm = read_fables_fee_apy(pairs[0])
        if farm is None:
            reason = f"пул фарма по паре {pairs[0][0]}/{pairs[0][1]} не сопоставился"
        else:
            try:
                daily_fees = mean_daily_fees(fetch_pool_history().get(farm["pool_id"]))
            except Exception as exc:
                reason = f"история комиссий: {type(exc).__name__}: {exc}"[:160]
            position = my_farm_position(rows, farm, daily_fees)
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"[:160]
    return {
        "farm": farm,
        "position": position,
        "daily_fees_usd": daily_fees,
        "pairs": pairs,
        "pair_source": pair_source,
        "farm_reason": reason,
    }


def rate_fields(farm_live: dict | None = None, manual: dict | None = None) -> dict:
    """Поля для интерфейса: значение, метка, источник, время, метки качества."""
    manual = manual or RATES["manual"]
    return {
        "farm": resolve(farm_live, float(manual["farm_apy"])),
    }
