"""Merkl: где платят за то, что у тебя уже есть.

Merkl — площадка, через которую протоколы раздают награды: кампания платит тем,
кто держит токен, внёс его в лендинг, занял под него или поставил в пул. Вопрос
Сергея был «где платят за то, что у меня уже есть», и это ровно тот разрез, в
котором считается доход: не «APR на TVL пула», а деньги на его собственный
размер. Пулы с TVL в $50к и 200% годовых отсекаются порогом, а не показываются
первыми — из них нельзя выйти, не обвалив цену.

Два числа, которые нужно держать врозь:

* `apr` из API — награды кампании, приведённые к её TVL: `dailyRewards × 365 /
  tvl`. Проверено на живых данных (Curve PYUSD-crvUSD: 12 270 $/день при TVL
  $44,8 млн → 9,995%).
* доход на размер Сергея — награды распределяются пропорционально депозиту,
  поэтому доля = `депозит / (TVL + депозит)`, и влив денег понижает фактический
  процент. Считать `депозит × apr / 100` и показывать как факт — врать: это
  верхняя граница «если бы мой депозит ничего не разбавлял».

Отдельно: у кампаний есть `nativeApr` — комиссии самого протокола. Их показываем
как есть (это не эмиссия), а `totalApr = apr + nativeApr`.
"""

from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://api.merkl.xyz/v4/opportunities"
SNAPSHOT = Path("data/merkl.json")

# Версия правил отбора: поднимать при правке фильтров, классов или модели дохода.
# Кэш Streamlit не видит правок в этом модуле и без версии держит старый список
# (грабли витрины: Solana оставалась на экране 6 часов после удаления).
SELECTION_VERSION = 1

# Сети Merkl, которые не взять EVM-кошельками Сергея. Список ведём явно: новая
# не-EVM сеть у Merkl должна попасть сюда, иначе она тихо просочится в вывод.
NON_EVM_CHAINS = frozenset({"Stellar", "Sui"})

# Что кампания требует сделать. Формулировки — как их читает Сергей, а не как их
# называет API.
ACTION_LABELS = {
    "HOLD": "держать",
    "LEND": "внести в лендинг",
    "BORROW": "занять",
    "POOL": "LP-пул",
    "STAKE": "стейк",
    "DROP": "клейм",
}
ACTION_ORDER = ("HOLD", "LEND", "BORROW", "POOL", "STAKE", "DROP")

# Смежные активы: то, что у Сергея есть, и его обёртки/производные формы.
# Один тикер — один класс (иначе wstETH попадёт и в ETH, и в LDO, и размер
# позиции разъедется), поэтому столкновения ловит тест.
TOKEN_CLASSES: dict[str, tuple[str, ...]] = {
    "ETH": ("WETH", "ETH", "wstETH", "rETH", "eETH", "weETH", "stETH", "ETHx", "sfrxETH", "mETH"),
    "BTC": ("WBTC", "cbBTC", "tBTC", "tBTCv2", "LBTC", "solvBTC", "wBTC", "earnCBTC", "cBTC"),
    "USDC": ("USDC", "USDC.e", "USDbC"),
    "USDT": ("USDT", "USDT0"),
    "DAI": ("DAI", "sDAI", "USDS", "sUSDS"),
    "USDe": ("USDe", "sUSDe"),
    "AERO": ("AERO", "veAERO"),
    "CRV": ("CRV", "cvxCRV", "sdCRV", "asdCRV"),
    "CVX": ("CVX", "vlCVX"),
    "LDO": ("LDO",),
    "ARB": ("ARB", "ARB.e"),
    "HYPE": ("HYPE", "WHYPE", "kHYPE"),
    "AAVE": ("AAVE", "aEthAAVE"),
    "JUP": ("JUP",),
}

# Награды, которые считаем деньгами: стейблы и мейджоры. Всё прочее помечаем —
# награда в собственном токене протокола кончается вместе с кампанией. Сравнение
# без учёта регистра: у Merkl встречается `wETH` и `USDC.e`.
MAJOR_REWARDS = frozenset({
    "usdc", "usdc.e", "usdbe", "usdt", "usdt0", "dai", "usds", "susds", "usde",
    "susde", "eth", "weth", "wbtc", "cbbtc", "steth", "wsteth", "usdg", "usdr",
})

# Пылевой TVL: APR там ничего не значит (награды размазаны на копейки ликвидности).
DUST_TVL = 25_000.0

DEFAULT_MIN_TVL = 100_000.0

# Как считать порядок строк. Подписи читаются как вопрос «что важнее».
SORTS = {
    "campaign": "деньги за время кампании",
    "year": "в пересчёте на год",
    "money": "доля настоящих денег в награде",
}


def _class_of(symbol: str) -> str | None:
    """Класс актива по тикеру, без учёта регистра: у Merkl встречается `wETH`,
    `earnCBTC`, `WHYPE` — сравнение по точному написанию теряло такие кампании."""
    if not symbol:
        return None
    for cls, aliases in TOKEN_CLASSES.items():
        if any(symbol.lower() == a.lower() for a in aliases):
            return cls
    return None


def _index_aliases() -> dict[str, str]:
    """Обратный указатель тикер → класс, со проверкой на столкновения."""
    out: dict[str, str] = {}
    for cls, aliases in TOKEN_CLASSES.items():
        for alias in aliases:
            key = alias.lower()
            if key in out and out[key] != cls:
                raise ValueError(f"тикер {alias} попал в два класса: {out[key]} и {cls}")
            out[key] = cls
    return out


ALIASES = _index_aliases()


def fetch_live(*, per_page: int = 100, max_pages: int = 15, tries: int = 4) -> list[dict]:
    """Живые кампании Merkl, все действия и сети (794 записи на 20.12.2026).

    Без фильтра по действию: платят не только за LP — за хранение (HOLD),
    депозит в лендинг (LEND) и даже за занятые деньги (BORROW), а интересное
    обнаруживается как раз за пределами «пулов».
    """
    url = f"{API}?status=LIVE&items={per_page}"
    rows: list[dict] = []
    page = 0
    while page < max_pages:
        last: Exception | None = None
        data = None
        for attempt in range(tries):
            try:
                req = urllib.request.Request(
                    f"{url}&page={page}",
                    headers={"User-Agent": "defi-dashboard/1.35 (+personal)",
                             "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode())
                break
            except Exception as exc:  # noqa: BLE001 — источник внешний
                last = exc
                time.sleep(1.5 * (attempt + 1))
        if data is None:
            if rows:      # частичный ответ лучше падения всего блока
                break
            raise RuntimeError(f"Merkl не ответил: {last}")
        if not data:
            break
        rows += data
        if len(data) < per_page:
            break
        page += 1
    return rows


def _ts(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _date(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%d.%m.%y") if ts else ""


def reward_parts(raw: dict) -> list[tuple[str, float]]:
    """Из чего состоит награда: [(тикер, $ в день)], по убыванию денег.

    Разбивка нужна, потому что список тикеров обманывает. У пула Looputo на
    Ethereum Merkl пишет «платят LOP, wETH», а в деньгах это чистый wETH:
    2 499 999 LOP стоят $0, и без разбора кампания выглядела бы как награда в
    мусорном токене. Сумма разбивки сходится с `dailyRewards` (проверено на
    живых данных), поэтому долей можно верить.
    """
    parts: dict[str, float] = {}
    for item in (raw.get("rewardsRecord") or {}).get("breakdowns") or []:
        token = item.get("token") or {}
        symbol = str(token.get("symbol") or "")
        if not symbol:
            continue
        try:
            decimals = int(token.get("decimals") or 18)
            amount = int(item.get("amount") or 0) / (10 ** decimals)
        except (TypeError, ValueError):
            continue
        usd = amount * float(token.get("price") or 0.0)
        parts[symbol] = parts.get(symbol, 0.0) + usd
    return sorted(parts.items(), key=lambda kv: -kv[1])


def reward_split(raw: dict) -> dict:
    """«Чем платят» в долях и сколько из этого настоящие деньги."""
    parts = reward_parts(raw)
    total = sum(usd for _, usd in parts)
    major = sum(usd for sym, usd in parts if sym.lower() in MAJOR_REWARDS)
    pct = 100.0 * major / total if total > 0 else 0.0
    # Доли меньше процента в подписи не нужны: «ZAMA 100% + PENDLE 0%» читается как
    # две награды, хотя вторая — округление до нуля.
    shown = [(sym, usd) for sym, usd in parts if total > 0 and usd / total >= 0.01]
    if not shown:
        label = ", ".join(sym for sym, _ in parts[:2]) or "—"
    else:
        label = " + ".join(f"{sym} {100.0 * usd / total:.0f}%" for sym, usd in shown[:2])
        if len(shown) > 2:
            label += f" +{len(shown) - 2}"
    return {"pays": label or "—", "major_pct": pct, "parts": parts,
            "reward_major": pct >= 50.0}


def normalize(raw: dict) -> dict:
    """Сырая кампания Merkl → строка для отбора."""
    chain = (raw.get("chain") or {}).get("name") or ""
    protocol = (raw.get("protocol") or {}).get("name") or ""
    tokens = [str(t.get("symbol") or "") for t in (raw.get("tokens") or [])]
    classes = [_class_of(s) for s in tokens]
    split = reward_split(raw)
    action = str(raw.get("action") or "")
    ends = _ts(raw.get("latestCampaignEnd")) or _ts(raw.get("earliestCampaignEnd"))
    name = str(raw.get("name") or "").replace("Provide liquidity to ", "").strip()
    return {
        "id": str(raw.get("id") or ""),
        "action": action,
        "need": ACTION_LABELS.get(action, action.lower() or "?"),
        "chain": chain,
        "chain_id": raw.get("chainId"),
        "evm": chain not in NON_EVM_CHAINS,
        "protocol": protocol,
        "detail": name,
        "tokens": tokens,
        "classes": classes,
        "lp": len(tokens) > 1 and action == "POOL",
        "what": "/".join(tokens) if tokens else name,
        "rewards": [sym for sym, _ in split["parts"]],
        "pays": split["pays"],
        "major_pct": split["major_pct"],
        "reward_major": split["reward_major"],
        "apr": float(raw.get("apr") or 0.0),
        "native_apr": float(raw.get("nativeApr") or 0.0),
        "tvl": float(raw.get("tvl") or 0.0),
        "daily_usd": float(raw.get("dailyRewards") or 0.0),
        "tvl_dust": float(raw.get("tvl") or 0.0) < DUST_TVL,
        "ends": ends,
        "ends_label": _date(ends),
        "url": str(raw.get("depositUrl") or ""),
        "steps": raw.get("howToSteps") or [],
    }


def holdings_by_class(rows) -> dict[str, float]:
    """Сколько у Сергея есть по классам активов, $ — из того же снимка портфеля.

    Считается той же функцией, что питает раздел «Портфель»: иначе блок наград и
    раздел портфеля показывали бы разные размеры одной и той же позиции.
    """
    out: dict[str, float] = {}
    for row in rows:
        token = str(row.get("token") or "")
        cls = _class_of(token.upper()) or _class_of(token)
        if not cls:
            continue
        out[cls] = out.get(cls, 0.0) + float(row.get("value") or 0.0)
    return out


def capacity(opp: dict, holdings: dict[str, float]) -> tuple[float, str]:
    """Сколько Сергей может занести, не покупая ничего: $ и чего не хватает.

    Логика зависит от того, что кампания требует:

    * **LP-пул** — нужны обе ноги, поэтому ёмкость задаёт меньшая: половина
      пары — не «своё», а покупка. Это и есть разница между «платят за то, что
      у тебя есть» и «платят за то, что придётся купить»;
    * **хранение, депозит и заём** — подойдёт любой из перечисленных токенов:
      у Merkl в списке идут и vault-токен, и его базовый актив, и в разных
      кампаниях требуется то один, то другой. Браузер показывает первый, значит
      ёмкость считается по тому из них, который у Сергея есть.
    """
    classes = [c for c in opp.get("classes") or []]
    tokens = list(opp.get("tokens") or [])
    if not tokens:
        return 0.0, ""
    if opp.get("lp"):
        unknown = [s for c, s in zip(classes, tokens) if c is None]
        if unknown:
            return 0.0, f"докупать: {', '.join(unknown)}"
        amounts = [holdings.get(c, 0.0) for c in classes]
        need = [s for c, s, amt in zip(classes, tokens, amounts) if amt <= 0]
        if need:
            return 0.0, f"докупать: {', '.join(need)}"
        return min(amounts), ""
    # Хранение, депозит и заём: годится любой из перечисленных токенов, который у
    # меня есть. Незнакомый тикер в паре с известным не обнуляет ёмкость — иначе
    # «USDrf/USDC», где нужен только USDC, читалась бы как «нечем зайти».
    best = max((holdings.get(c, 0.0) for c in classes if c), default=0.0)
    if best <= 0:
        return 0.0, f"нет: {', '.join(tokens)}"
    return best, ""


def income(daily_usd: float, tvl: float, deposit: float) -> float:
    """Доход за год, $: награды делятся пропорционально депозиту.

    `deposit × apr / 100` — верхняя граница, которая молча предполагает, что
    депозит не разбавляет пул. Здесь доля считается честно: `депозит / (TVL +
    депозит)`, поэтому в пул на $3 000 депозит $500 идёт с заметной потерей.
    """
    if deposit <= 0 or tvl + deposit <= 0:
        return 0.0
    return 365.0 * max(daily_usd, 0.0) * deposit / (tvl + deposit)


def apr_after(tvl: float, deposit: float) -> float:
    """Каким станет APR наград для пула после входа Сергея, % (размытие)."""
    if tvl + deposit <= 0:
        return 0.0
    return 100.0 * tvl / (tvl + deposit)


def select(opps: list[dict], holdings: dict[str, float], *,
           actions: tuple[str, ...] | None = None,
           amount: float = 250.0,
           min_tvl: float = DEFAULT_MIN_TVL,
           evm_only: bool = True,
           affordable_only: bool = False,
           sort_by: str = "campaign",
           limit: int = 20) -> list[dict]:
    """Кампании, которые касаются активов Сергея, по убыванию дохода на его размер."""
    out: list[dict] = []
    for raw in opps:
        opp = normalize(raw)
        if evm_only and not opp["evm"]:
            continue
        if actions and opp["action"] not in actions:
            continue
        if opp["tvl"] < min_tvl or opp["apr"] <= 0 or opp["daily_usd"] <= 0:
            continue
        cap, missing = capacity(opp, holdings)
        if affordable_only and cap <= 0:
            continue
        deposit = min(amount, cap) if cap > 0 else amount
        per_year = income(opp["daily_usd"], opp["tvl"], deposit)
        # Годовой доход — привычная мерка, но кампании кончаются: у всплеска на
        # две недели «$275 в год» превращается в $10, которые реально дойдут.
        # Поэтому рядом считаем доход за время, что кампании осталось жить.
        left = max(0.0, (opp["ends"] - time.time()) / 86400.0) if opp["ends"] else 0.0
        row = dict(opp)
        row.update({
            "mine_usd": cap,
            "missing": missing,
            "deposit": deposit,
            "per_year": per_year,
            "days_left": left,
            # Сколько из дохода придёт деньгами (стейблы, ETH, BTC), а сколько —
            # токеном протокола, который кончится вместе с кампанией.
            "per_year_money": per_year * opp["major_pct"] / 100.0,
            "per_campaign": (income(opp["daily_usd"], opp["tvl"], deposit) / 365.0 * min(left, 365)
                             if left > 0 else per_year),
            "apr_after": apr_after(opp["tvl"], deposit),
        })
        out.append(row)
    # Порядок по умолчанию — деньги, которые реально дойдут до конца кампании, а
    # не годовые проценты: у десятидневного всплеска под 110% годовыми до конца
    # доходит восьмая часть, и первое место по «доходности» было бы ложью.
    key = {"campaign": lambda r: -r["per_campaign"],
           "year": lambda r: -r["per_year"],
           "money": lambda r: -r["per_year_money"]}.get(sort_by, lambda r: -r["per_campaign"])
    out.sort(key=key)
    return out[:limit]


def by_asset(opps: list[dict], *, evm_only: bool = True,
             min_tvl: float = DEFAULT_MIN_TVL) -> dict[str, int]:
    """Сколько живых кампаний приходится на каждый класс активов.

    Ноль здесь — тоже ответ: «по AERO, CRV, CVX, LDO, ARB и JUP Merkl сейчас не
    платит ничего» закрывает вопрос быстрее, чем пустая таблица.
    """
    counts = {cls: 0 for cls in TOKEN_CLASSES}
    for raw in opps:
        opp = normalize(raw)
        if evm_only and not opp["evm"]:
            continue
        if opp["tvl"] < min_tvl or opp["apr"] <= 0 or opp["daily_usd"] <= 0:
            continue
        for cls in {c for c in opp["classes"] if c}:
            counts[cls] = counts.get(cls, 0) + 1
    return counts


def save_snapshot(rows: list[dict]) -> None:
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(
        {"read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")


def load_snapshot() -> dict:
    try:
        data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"rows": [], "read_at": None}
    return {"rows": data.get("rows") or [], "read_at": data.get("read_at")}
