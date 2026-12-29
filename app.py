"""DeFi Dashboard — цены, портфель на кошельках, Aave, Hyperliquid, карри.

Запуск:  streamlit run app.py
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone

import altair as alt
import pandas as pd
import streamlit as st

from src.amm import positions as amm_positions
from src.amm import refresh_anchors as amm_refresh_anchors
from src.amm import save_anchors as amm_save_anchors
from src.attribution import attribute, totals as attr_totals
from src.benchmark import build_series, daily_closes
from src.blue_chips import CHAINS as BLUE_CHAINS
from src.blue_chips import fetch_pools as blue_fetch_pools
from src.blue_chips import load_snapshot as blue_load_snapshot
from src.blue_chips import save_snapshot as blue_save_snapshot
from src.blue_chips import select as blue_select
from src.blue_chips import SELECTION_VERSION as BLUE_SELECTION_VERSION
from src.blue_chips import SORTS as BLUE_SORTS
from src.merkl import ACTION_LABELS as MERKL_ACTION_LABELS_RAW
from src.merkl import by_asset as merkl_by_asset
from src.merkl import fetch_live as merkl_fetch_live
from src.merkl import holdings_by_class as merkl_holdings_by_class
from src.merkl import load_snapshot as merkl_load_snapshot
from src.merkl import save_snapshot as merkl_save_snapshot
from src.merkl import select as merkl_select
from src.merkl import SELECTION_VERSION as MERKL_SELECTION_VERSION
from src.merkl import SORTS as MERKL_SORTS
from src.chains import hyperliquid_totals, native_balances
from src.config import (
    AAVE_PARAMS,
    APP_VERSION,
    BALANCES_MAX_AGE_H,
    BLUE_CHIPS,
    COST_BASIS,
    FARM_STATS_SINCE,
    FARM_VENUES,
    KEY_LEVELS,
    MERKL,
    POOL_COMPARE,
    PORTFOLIO,
    RATES,
    RESERVE_NORM,
    THRESHOLDS,
)
from src.cl import first_seen_map
from src.cl import portfolio as cl_portfolio
from src.data import portfolio_snapshot
from src.dca import SCHEMES, dca_plan, monthly_plan, parse_levels
from src.env import get
from src.fables import portfolio as fables_portfolio
from src.farm_history import active_positions as farm_active_positions
from src.farm_history import daily_fees as farm_daily_fees
from src.farm_history import fee_summary as farm_fee_summary
from src.farm_history import load as load_farm_history
from src.farm_history import position_key as farm_position_key
from src.flows import load as load_flows
from src.gm import PRESETS as GM_PRESETS
from src.gm import SCHEMES as GM_SCHEMES
from src.gm import gm_ladder
from src import goals as _goals_mod
from src import reserve as _reserve_mod
from src.modcache import fresh as _fresh

# `fresh` вместо обычного импорта: облачный процесс держит в `sys.modules` модуль
# из старой версии файла, и новая функция «не находится» до перезапуска контейнера
# (так 27.12.2026 упало приложение: ImportError на импорте `eta_line`).
eta_line = _fresh(_goals_mod, "eta_line")
money_usd = _fresh(_goals_mod, "money_usd")
portfolio_progress = _fresh(_goals_mod, "portfolio_progress")
stable_reserve = _fresh(_reserve_mod, "reserve")
reserve_status = _fresh(_reserve_mod, "status")
from src.growth import asset_growth, fmt_qty
from src.history import add_snapshot, load as load_history, monthly_report, summary
from src.levels import history as levels_history
from src.levels import ladders as levels_ladders
from src.levels import load as levels_load
from src.levels import load_file as levels_load_file
from src.levels import merge as levels_merge
from src.levels import view as levels_view
from src.metrics import (
    allocations,
    dust,
    health_factor_report,
)
from src.prices import get_quotes_by_ids
from src.prices import get_prices as get_asset_prices
from src.rates import age_hours as rate_age_hours
from src.rates import rate_fields
from src.rates import snapshot as rates_snapshot
from src.revert import compare as pools_compare
from src.revert import implied_apr as pools_apr
from src.revert import liquidity_per_dollar as pools_per_dollar
from src.revert import MIN_VOLUME as POOL_MIN_VOLUME
from src.revert import WINDOWS as POOL_WINDOWS
from src.revert import liquidity_from_position as pools_liquidity
from src.revert import price_from_tick as pools_price_from_tick
from src.savings import load as load_savings
from src.savings import progress as savings_progress
from src.scenarios import critical_drops, eth_shock_table, hf_after_drop
from src.valueverse import WINDOW_DAYS, WINDOW_LABELS
from src.valueverse import age_hours as valueverse_age_hours
from src.valueverse import load as valueverse_load
from src.valueverse import save as valueverse_save
from src.valueverse import snapshot as valueverse_snapshot
from src.wallet import RPC, aave_account, is_address
from src.watch import all_positions as watch_positions
from src.watch import load_state as watch_load_state
from src.zerion import age_hours as zerion_age_hours
from src.zerion import load as zerion_load
from src.zerion import save as zerion_save
from src.zerion import snapshot as zerion_snapshot

MAIN_ASSETS = ("BTC", "ETH", "HYPE")
MAIN_ASSET_IDS = (1, 1027, 32196)  # id монет в CoinMarketCap

st.set_page_config(page_title="DeFi Dashboard", page_icon="📊", layout="wide")


# ------------------------------------------------------------------ секреты
def seed_env_from_secrets() -> None:
    """На Streamlit Cloud нет .env — значения приходят из st.secrets.

    Список ключей обязан совпадать с тем, что читает код: ключ, забытый здесь,
    на Cloud оказывается пустым, и раздел молча показывает «данных нет».
    За этим следит тест SecretsSeedingTest.
    """
    try:
        secrets = dict(st.secrets)
    except Exception:
        return
    for key in ("CMC_API_KEY", "WALLET_ADDRESSES", "WALLET_ADDRESS",
                "ZERION_API_KEY", "VALUEVERSE_API_KEY", "APP_PASSWORD"):
        if secrets.get(key) and not os.environ.get(key):
            os.environ[key] = str(secrets[key])


seed_env_from_secrets()


# ------------------------------------------------------------------ пароль
def require_password() -> None:
    """Простая защита: если в secrets задан APP_PASSWORD, просим его ввести."""
    try:
        expected = st.secrets.get("APP_PASSWORD", "")
    except Exception:
        expected = ""
    if not expected:
        return
    if st.session_state.get("authed"):
        return
    st.title("DeFi Dashboard")
    entered = st.text_input("Пароль", type="password")
    if st.button("Войти"):
        if entered == expected:
            st.session_state["authed"] = True
            st.rerun()
        st.error("Неверный пароль")
    st.stop()


require_password()


# ------------------------------------------------------------------ кэш
@st.cache_data(ttl=1800, show_spinner=False)
def cached_quotes(ids: tuple[int, ...]) -> tuple[dict, str | None]:
    """Цены главных активов по id, разложенные по тикерам."""
    raw, err = get_quotes_by_ids(list(ids))
    return ({v["symbol"]: v for v in raw.values()}, err)


@st.cache_data(ttl=300, show_spinner=False)
def cached_native(addresses: tuple[str, ...]) -> list[dict]:
    return native_balances(list(addresses))


@st.cache_data(ttl=60, show_spinner=False)
def cached_hl(addresses: tuple[str, ...]) -> dict:
    return hyperliquid_totals(list(addresses))


@st.cache_data(ttl=30, show_spinner=False)
def cached_aave(address: str, chain: str) -> dict:
    return aave_account(address, chain)


@st.cache_data(ttl=1800, show_spinner=False)
def cached_rates(addresses: tuple[str, ...]) -> dict:
    """Живые ставка займа и доходность фарма. Сеть молчит — придут None."""
    return rates_snapshot(list(addresses))


@st.cache_data(ttl=900, show_spinner=False)
def cached_fables(addresses: tuple[str, ...]) -> dict:
    """Позиции в Fables с цепи: капитал, комиссии, статус диапазона, доходность."""
    return fables_portfolio(list(addresses))


@st.cache_data(ttl=900, show_spinner=False)
def cached_cl(addresses: tuple[str, ...]) -> dict:
    """Позиции в концентрированной ликвидности: Uniswap V3 и Aerodrome Slipstream."""
    return cl_portfolio(list(addresses), first_seen=first_seen_map(load_farm_history()))


@st.cache_data(ttl=900, show_spinner=False)
def cached_amm(addresses: tuple[str, ...], known_pools: tuple[str, ...] = ()) -> dict:
    """LP-позиции, которые держит протокол (vfat → Aerodrome): NFT на кошельке нет.

    `known_pools` — пулы, уже прочитанные из контракта (`cached_cl`): без этого
    одна и та же позиция приходила бы дважды — как NFT и как вклад в протоколе.
    """
    return amm_positions(list(addresses), known_pools=known_pools)


@st.cache_data(ttl=10800, show_spinner=False)
def cached_portfolio() -> tuple[pd.DataFrame, float, str | None, str | None]:
    """Портфель с ценами CoinMarketCap. Кэш 3 часа: несколько обновлений в сутки."""
    return portfolio_snapshot()


@st.cache_data(ttl=3600, show_spinner=False)
def cached_pools(price: float, low: float, high: float,
                 position_key: tuple | None = None) -> dict:
    """Пул-сравнение из индексатора Revert: ставка и бэктест позиции по окнам."""
    position = None
    if position_key:
        position = {"tick_lower": position_key[0], "tick_upper": position_key[1],
                    "liquidity": position_key[2], "capital_usd": position_key[3],
                    "decimals": (position_key[4], position_key[5])}
    return pools_compare(price, low, high, chains=tuple(POOL_COMPARE["chains"]),
                         days=int(POOL_COMPARE["days"]), position=position)


@st.cache_data(ttl=300, show_spinner=False)
def cached_level_prices(items: tuple[tuple[str, int], ...]) -> tuple[dict, str, str | None]:
    """Цены для ключевых точек: сначала CMC, при сбое — DeFiLlama (ключ не нужен)."""
    return get_asset_prices({symbol: coin_id for symbol, coin_id in items})


def rate_caption(field: dict, live: float | None = None) -> None:
    """Подпись под полем: откуда число, когда прочитано, чем помечено."""
    parts = [f"Источник: {field['label']}"]
    if field.get("detail"):
        parts.append(str(field["detail"]))
    hours = rate_age_hours(field.get("read_at"))
    if hours is not None:
        parts.append("прочитано только что" if hours < 1 / 60 else f"прочитано {hours:.0f} ч назад")
    if field.get("flags"):
        parts.append("метки: " + ", ".join(field["flags"]))
    if live is not None:
        parts.append(f"живое значение {live:.0f}%")
    st.caption(" · ".join(parts))


st.markdown('<div id="top"></div>', unsafe_allow_html=True)
st.title("DeFi Dashboard")

# ------------------------------------------------------------------ цены
quotes, price_error = cached_quotes(MAIN_ASSET_IDS)
if price_error:
    st.warning(price_error)

if quotes:
    cols = st.columns(len(MAIN_ASSETS))
    for col, symbol in zip(cols, MAIN_ASSETS):
        q = quotes.get(symbol)
        if not q:
            col.metric(symbol, "—")
            continue
        col.metric(symbol, f"${q['price']:,.2f}", f"{q['change_24h']:+.2f}% за 24ч")
    st.caption("Цены — CoinMarketCap, кэш 30 минут.")

# ------------------------------------------------------------------ навигация
NAV_CSS = """
<style>
.nav-links { display:flex; gap:8px; flex-wrap:wrap; margin:4px 0 14px; }
.nav-links a {
  padding:6px 13px; border:1px solid rgba(255,255,255,.18); border-radius:9px;
  text-decoration:none; color:#E6EDF3; font-size:14px; line-height:1.2;
}
.nav-links a:hover { background:rgba(79,139,249,.16); border-color:#4F8BF9; }
.nav-links.nav-vertical { flex-direction:column; gap:6px; margin:2px 0 10px; }
.nav-links.nav-vertical a { display:block; width:100%; box-sizing:border-box; text-align:left; }
.nav-anchor { position:relative; top:-70px; }
.to-top { text-align:right; margin:-4px 0 2px; }
.to-top a {
  padding:3px 10px; border:1px solid rgba(255,255,255,.18); border-radius:8px;
  text-decoration:none; color:#9FB0C0; font-size:12px; line-height:1.2;
}
.to-top a:hover { background:rgba(79,139,249,.16); border-color:#4F8BF9; color:#E6EDF3; }
</style>
"""

NAV_ITEMS = (
    ("Лендинг", "nav-lending"),
    ("Фарм", "nav-farm"),
    ("Витрина", "nav-blue"),
    ("Merkl", "nav-merkl"),
    ("Сравнение пулов", "nav-pools"),
    ("Сценарий", "nav-scenario"),
    ("DCA", "nav-dca"),
    ("GM", "nav-gm"),
    ("Ключевые точки", "nav-levels"),
    ("Месячный режим", "nav-monthly"),
    ("Портфель", "nav-portfolio"),
    ("Valuations", "nav-valuations"),
    ("Отчёт", "nav-report"),
    ("Мои цели", "nav-trip"),
)

# Merkl: подписи действий → коды API. «все» — без фильтра по действию; порядок
# как у Merkl, чтобы «держать» не уезжало вниз списка.
MERKL_ACTION_LABELS = {"все": None, **{label: code for code, label in MERKL_ACTION_LABELS_RAW.items()}}

# id монет для цен ключевых точек — берём из портфеля, чтобы не дублировать таблицу.
LEVEL_ASSET_IDS = {row["token"]: row["cmc_id"] for row in PORTFOLIO}


def top_link() -> None:
    """Ссылка «в начало»: якорь на самый верх страницы, чтобы не крутить колесо."""
    st.markdown(
        '<div class="to-top"><a href="#top">↑ в начало</a></div>', unsafe_allow_html=True
    )


def anchor(section_id: str) -> None:
    """Ставит якорь перед разделом, чтобы навигация точно попадала в него."""
    st.markdown(
        f'<div id="{section_id}" class="nav-anchor"></div>', unsafe_allow_html=True
    )
    top_link()


def render_nav() -> None:
    """Меню разделов: ссылки-якоря на блоки страницы."""
    links = "".join(f'<a href="#{sid}">{label}</a>' for label, sid in NAV_ITEMS)
    st.markdown(f'<div class="nav-links nav-vertical">{links}</div>', unsafe_allow_html=True)


st.markdown(NAV_CSS, unsafe_allow_html=True)

# ------------------------------------------------------------------ сайдбар
with st.sidebar:
    render_nav()
    st.divider()
    st.header("Кошельки")
    default_addresses = get("WALLET_ADDRESSES") or get("WALLET_ADDRESS")
    raw_addresses = st.text_area(
        "Адреса (по одному в строке)",
        value=default_addresses.replace(",", "\n"),
        height=90,
        help="Публичные EVM-адреса. Приватные ключи не нужны и не запрашиваются.",
    )
    parsed = [a.strip() for a in re.split(r"[\s,;]+", raw_addresses) if a.strip()]
    addresses = [a for a in parsed if is_address(a)]
    if bad := [a for a in parsed if not is_address(a)]:
        st.warning(f"Похоже на опечатку: {', '.join(bad)}")

    chain = st.selectbox("Сеть для Aave", options=list(RPC.keys()), index=0)
    use_chain = st.checkbox("Брать HF и суммы из сети", value=bool(addresses))

# Параметры позиции руками больше не вводятся: базовые значения — из config.py,
# живая комиссионная доходность пула фарма — из rates.py.
hf_manual = float(AAVE_PARAMS["hf"])
lt_manual = float(AAVE_PARAMS["lt"])
rates_now = cached_rates(tuple(addresses))
fields = rate_fields(rates_now.get("farm"))
farm_apy = float(fields["farm"]["value"])

# ------------------------------------------------------------------ данные с сети
native_rows: list[dict] = []
aave_rows: list[dict] = []
hl = {"total_value": 0.0, "accounts": [], "errors": []}

if addresses:
    try:
        native_rows = cached_native(tuple(addresses))
    except Exception as exc:
        st.error(f"Балансы: {exc}")

    try:
        hl = cached_hl(tuple(addresses))
    except Exception as exc:
        st.warning(f"Hyperliquid: {exc}")

    if use_chain:
        for address in addresses:
            try:
                acc = cached_aave(address, chain)
                acc["address"] = address
                aave_rows.append(acc)
            except Exception as exc:
                st.sidebar.error(f"Aave {address[:8]}…: {exc}")

with_debt = [r for r in aave_rows if r["has_debt"]]
collateral_usd = sum(r["collateral_usd"] for r in aave_rows)
debt_usd = sum(r["debt_usd"] for r in aave_rows)

if with_debt:
    hf = min(r["health_factor"] for r in with_debt)
    lt = next(r["liquidation_threshold"] for r in with_debt if r["health_factor"] == hf)
else:
    hf, lt = hf_manual, lt_manual

# ------------------------------------------------------------------ кошельки
wallet_usd = 0.0
if native_rows:
    prices = {k: v["price"] for k, v in quotes.items()}
    for r in native_rows:
        if r["amount"] <= 0:
            continue
        wallet_usd += float(r["amount"]) * prices.get(r["symbol"], 0.0)

total = wallet_usd + collateral_usd + float(hl.get("total_value") or 0)

m1, m2, m3, m4 = st.columns(4)
m1.metric("Всего", f"${total:,.0f}")
m2.metric("Залог в Aave", f"${collateral_usd:,.0f}")
m3.metric("Долг в Aave", f"${debt_usd:,.0f}")
m4.metric("Hyperliquid", f"${hl.get('total_value', 0):,.2f}")

if hl.get("positions"):
    with st.expander(f"Позиции Hyperliquid: {len(hl['positions'])}"):
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Монета": p["coin"],
                        "Размер": p["size"],
                        "Вход": p["entry_px"],
                        "PnL": f"${p['unrealized_pnl']:,.2f}",
                        "Плечо": p["leverage"],
                    }
                    for p in hl["positions"]
                ]
            ),
            hide_index=True,
            width="stretch",
        )
for err in hl.get("errors", []):
    st.caption(f"Hyperliquid: {err}")

# ------------------------------------------------------------------ лендинг
hfr = health_factor_report(hf, lt)

anchor("nav-lending")
st.subheader("Позиция в лендинге")
c1, c2, c3 = st.columns(3)
c1.metric("Health factor", f"{hf:.2f}", f"запас до 1.0: −{hfr['drop_to_liquidation_pct']:.0f}%")
c2.metric("Долг / залог", f"{hfr['debt_to_collateral_pct']:.0f}%")
c3.metric("Залог", f"${collateral_usd:,.0f}" if aave_rows else "—", f"долг ${debt_usd:,.0f}" if aave_rows else "нет адреса", delta_color="off")
st.caption(
    f"Доходность фарма {farm_apy:.1f}% — это комиссии пула Fables, эмиссия в расчёт не идёт. "
    "Ставка займа и карри из дашборда убраны."
)

if aave_rows:
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Кошелёк": f"{r['address'][:6]}…{r['address'][-4:]}",
                    "Залог": f"${r['collateral_usd']:,.0f}",
                    "Долг": f"${r['debt_usd']:,.0f}",
                    "LT": f"{r['liquidation_threshold']:.2f}",
                    "HF": f"{r['health_factor']:.2f}" if r["has_debt"] else "—",
                }
                for r in aave_rows
            ]
        ),
        hide_index=True,
        width="stretch",
    )

_accounts = zerion_load()
other_loans = [
    r
    for r in (_accounts.get("loans") or [])
    if float(r.get("usd") or 0) >= 1 and "aave" not in str(r.get("protocol", "")).lower()
]
if other_loans:
    st.markdown("**Вторая заёмная позиция (вне Aave)**")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Протокол": r["protocol"],
                    "Сеть": r["chain"],
                    "Долг": f"{r['symbol']} ${float(r['usd']):,.0f}",
                }
                for r in other_loans
            ]
        ),
        hide_index=True,
        width="stretch",
    )
    st.caption(
        "Залог этой позиции — kHYPE и WHYPE (HyperEVM), займ в USDT0. "
        "В HF выше она не входит: это другой банк, свой уровень здоровья смотри в интерфейсе HyperLend."
    )

if hf < THRESHOLDS["hf_watch"]:
    st.error(
        f"HF {hf:.2f} ниже рабочего уровня {THRESHOLDS['hf_watch']}: "
        f"до HF {THRESHOLDS['hf_action']} осталось −{hfr['drop_to_14_pct']:.0f}% по залогу. "
        "Пора гасить часть долга или докидывать залог."
    )

top_link()
st.subheader("Расстояние до ликвидации")
l1, l2, l3 = st.columns(3)
l1.metric("До HF 1.0", f"−{hfr['drop_to_liquidation_pct']:.0f}%")
l2.metric("До HF 1.5", f"−{hfr['drop_to_15_pct']:.0f}%")
l3.metric("До HF 1.4", f"−{hfr['drop_to_14_pct']:.0f}%")
st.caption(
    "Проценты — падение стоимости залога, при котором HF дойдёт до уровня. "
    "Долг считается как LT / HF от залога."
)

# ---- добор займа под целевой HF -------------------------------------------
top_link()
st.subheader("Добор займа: сколько ещё можно занять")
st.caption(
    "Сколько стейблов можно добрать в долг, чтобы после этого HF остался не ниже выбранного. "
    "Считается по каждому кошельку отдельно (у них разные LT и LTV) и сверяется с лимитом самого пула."
)

target_hf = st.slider(
    "Целевой HF после добора", min_value=1.3, max_value=2.5, value=1.7, step=0.05,
    help="HF = залог × LT / долг. Больше долг — ниже HF: цель 1.7 значит, что после добора "
         "запас остаётся 1.7, а не «на грани».",
)

if with_debt:
    def cap_up_to(row, target: float) -> float:
        """Дополнительный долг, при котором HF станет равен target."""
        collateral_lt = float(row["collateral_usd"]) * float(row["liquidation_threshold"])
        return max(collateral_lt / target - float(row["debt_usd"]), 0.0)

    cap_rows = []
    for r in with_debt:
        by_hf = cap_up_to(r, target_hf)
        by_ltv = max(float(r.get("available_usd") or 0), 0.0)
        cap_rows.append(
            {
                "Кошелёк": f"{r['address'][:6]}…{r['address'][-4:]}",
                "Долг сейчас": f"${float(r['debt_usd']):,.0f}",
                f"До HF {target_hf:.2f}": f"${by_hf:,.0f}",
                "Лимит пула (LTV)": f"${by_ltv:,.0f}",
                "Можно взять": f"${min(by_hf, by_ltv):,.0f}",
            }
        )
    total_by_hf = sum(cap_up_to(r, target_hf) for r in with_debt)
    total_by_ltv = sum(max(float(r.get("available_usd") or 0), 0.0) for r in with_debt)
    take = min(total_by_hf, total_by_ltv)

    d1, d2 = st.columns(2)
    d1.metric(f"Можно добрать до HF {target_hf:.2f}", f"${total_by_hf:,.0f}",
              f"из них доступно ${take:,.0f}", delta_color="off")
    d2.metric("Лимит пула по LTV", f"${total_by_ltv:,.0f}",
              "формальный потолок, без учёта HF", delta_color="off")

    st.dataframe(pd.DataFrame(cap_rows), hide_index=True, width="stretch")

    ladder = []
    debt_now = sum(float(r["debt_usd"]) for r in with_debt)
    for level in (1.8, 1.7, 1.6, 1.5, 1.4):
        add = sum(cap_up_to(r, level) for r in with_debt)
        ladder.append(
            {
                "Целевой HF": f"{level:.2f}",
                "Дополнительный долг": f"${add:,.0f}" if add > 0 else "уже ниже",
                "Долг станет": f"${debt_now + add:,.0f}",
                "Лимит пула упирается": "да" if add > total_by_ltv else "нет",
            }
        )
    st.dataframe(pd.DataFrame(ladder), hide_index=True, width="stretch")

    if total_by_ltv > total_by_hf:
        main = max(with_debt, key=lambda r: float(r["collateral_usd"]))
        hf_at_ltv = (sum(
            float(r["collateral_usd"]) * float(r["liquidation_threshold"]) for r in with_debt
        )) / (debt_now + total_by_ltv)
        st.caption(
            f"Пул формально разрешает занять ещё ${total_by_ltv:,.0f} — это LTV "
            f"{float(main['ltv']):.2f} на основном кошельке. Но на таком долге HF опустится "
            f"до {hf_at_ltv:.2f}, то есть почти к ликвидации: фактический предел задаёт HF, "
            "а не LTV, потому что LTV и порог ликвидации стоят близко."
        )
    st.caption(
        "Добор считается под уже выбранный залог. Если залог в ETH и BTC, при падении цены "
        "HF пойдёт вниз сам — занимать под цель 1.7 стоит с запасом на это движение."
    )

# ------------------------------------------------------- фарм: позиции и доходность
anchor("nav-farm")
st.subheader("Фарм")
st.caption(
    "Только площадки, где стоит капитал (список — в config.py, FARM_VENUES). "
    "NFT-позиции читаются из состояния пула: накопленные комиссии — по росту feeGrowth "
    "внутри полосы, доходность = (собранные + накопленные) / капитал / возраст; позиции "
    "младше суток шумят, смотри прежде всего на возраст. Если LP держит протокол (vfat), "
    "отдельного счётчика комиссий нет — доход считается приростом стоимости вклада, и "
    "первый замер только ставит якорь. Забранные комиссии NFT вписываются в "
    "data/cl_positions.json: из позиции прошлые сборы не читаются."
)

farm_now = cached_fables(tuple(addresses))
cl_now = cached_cl(tuple(addresses))
# Пулы, которые уже читаются из контракта: их не берём из индексатора второй раз.
_known_pools = tuple(sorted({
    str(r.get("pool") or r.get("range_id") or "").lower() for r in cl_now["live"]
    if (r.get("pool") or r.get("range_id"))
}))
amm_now = cached_amm(tuple(addresses), _known_pools)
farm_all = list(farm_now["live"]) + list(cl_now["live"]) + list(amm_now["live"])
# Только площадки, где реально стоит капитал: всё остальное читается, но в
# таблицу и наблюдатель не попадает (см. FARM_VENUES в config.py).
farm_live = farm_active_positions(farm_all, FARM_VENUES)

# Подписи площадок: у Fables её в данных нет, у NFT-позиций она из реестра.
CHAIN_LABELS = {"arbitrum": "Arbitrum", "base": "Base", "ethereum": "Ethereum",
                "robinhood": "Robinhood Chain"}


def venue_label(row: dict) -> str:
    """«Площадка (сеть)». Если площадка уже несёт скобку — сеть через точку.

    Второй вид нужен для LP, который держит протокол: там площадка записана как
    «Aerodrome (LP в протоколе)», и дописать «(Base)» дало бы две скобки подряд.
    """
    venue = str(row.get("venue") or "")
    chain = CHAIN_LABELS.get(str(row.get("chain")), row.get("chain"))
    if not venue:
        return "Fables (Robinhood Chain)"
    return f"{venue} · {chain}" if venue.endswith(")") else f"{venue} ({chain})"


farm_read, farm_btn = st.columns([3, 1], vertical_alignment="bottom")
with farm_read:
    _reads = [r for r in (farm_now.get("read_at"), cl_now.get("read_at")) if r]
    st.caption(
        "Прочитано с цепи: "
        + (datetime.fromisoformat(max(_reads)).astimezone().strftime("%H:%M:%S")
           if _reads else "нет данных")
        + "."
    )
with farm_btn:
    if st.button("Перечитать с цепи", use_container_width=True,
                 help="Забыть кэш и заново прочитать позиции, комиссии и доходность"):
        cached_fables.clear()
        cached_cl.clear()
        cached_amm.clear()
        st.rerun()

if not farm_live:
    _reasons = [r for r in (farm_now.get("reason"), cl_now.get("reason")) if r]
    if farm_all:
        st.caption(
            f"Позиции есть ({len(farm_all)}), но ни одна не на активной площадке: "
            "в FARM_VENUES сейчас только " + ", ".join(FARM_VENUES) + "."
        )
    else:
        st.caption("Активных позиций нет: " + ("; ".join(_reasons) or "все диапазоны закрыты") + ".")
else:
    _capital = sum(float(p["capital_usd"]) for p in farm_live)
    _fees = sum(float(p["fees_usd"]) for p in farm_live)
    _capital_days = sum(float(p["capital_usd"]) * float(p["days"] or 0) for p in farm_live)
    _apr_all = (_fees / _capital_days * 365 * 100) if _capital_days > 0 else None
    g1, g2, g3 = st.columns(3)
    g1.metric(
        "Капитал в позициях", f"${_capital:,.2f}",
        f"живых позиций: {len(farm_live)}", delta_color="off",
    )
    g2.metric(
        "Комиссии", f"${_fees:,.4f}",
        "собранные и накопленные", delta_color="off",
    )
    g3.metric(
        "Доходность по факту",
        f"{_apr_all:.2f}%" if _apr_all is not None else "—",
        "взвешенная по капиталу и возрасту", delta_color="off",
    )

    farm_table = pd.DataFrame([
        {
            "Пул": f"{p['pair']} · {venue_label(p)}",
            "Статус": p["status"],
            "Дней": (f"{p['days'] * 24:.1f} ч" if p["days"] and p["days"] < 1
                     else (f"{p['days']:.1f}" if p["days"] else "—")),
            "Капитал": f"${p['capital_usd']:,.2f}",
            "Собрано": f"${p['claimed_usd']:,.4f}",
            "Накоплено": f"${p['unclaimed_usd']:,.4f}",
            # Это доходность с открытия позиции, а не та, что считают суточные замеры
            # в блоке комиссий: числа законно разные, и колонка говорит, какая именно.
            "Доходность с открытия": f"{p['apr_pct']:.2f}%" if p["apr_pct"] is not None else "—",
                        "Доля активной ликв.": ("—" if p.get("kind") == "amm" else
                                                (f"{p['share_of_active_pct']:.2f}%"
                                                 if p["share_of_active_pct"] >= 0.01
                                                 else f"{p['share_of_active_pct']:.6f}%")),
        }
        for p in farm_live
    ])
    st.dataframe(farm_table, hide_index=True, width="stretch")

    if any(not p["in_range"] for p in farm_live):
        st.warning(
            "Часть позиций вне диапазона: комиссии начисляются только внутри полосы, "
            "пока цена за её краем — доход нулевой."
        )
    for p in farm_live:
        if p.get("kind") == "amm":
            st.caption(
                f"{p['pair']} · {venue_label(p)}: {p.get('note', '')}. Комиссии и награды "
                "vfat реинвестирует в тот же LP, поэтому отдельного «сколько собрано» у "
                "такой позиции нет — доход считается по прибавке токенов, а не по "
                "стоимости вклада: иначе курс второй валюты пула перебивает сами комиссии."
            )
            continue
        if p["in_range"]:
            _claim = (f" Сбор комиссий стоит {p['claim_fee_bps'] / 100:.2f}% от суммы."
                      if p.get("claim_fee_bps") else "")
            st.caption(
                f"{p['pair']} · {venue_label(p)}: в позиции {p['amount0']:.6f} "
                f"{p['base_symbol']} и {p['amount1']:,.2f} {p['quote_symbol']}.{_claim}"
            )

    # Долив капитала делает «доходность по факту» обманчиво низкой: она делит все
    # комиссии за весь срок на новый, больший капитал. Пока новый слой не наберёт
    # свои комиссии, честная цифра — комиссии за сутки в графике ниже.
    _cap_hist = load_farm_history()
    for p in farm_live:
        _key = farm_position_key(p)
        _caps = [float(r["capital_usd"]) for r in _cap_hist
                 if str(r.get("key") or "").lower() == _key and r.get("capital_usd")]
        if len(_caps) >= 2 and _caps[-2] > 0 and abs(_caps[-1] - _caps[-2]) / _caps[-2] > 0.2:
            st.caption(
                f"Капитал в позиции изменился с ${_caps[-2]:,.2f} на ${_caps[-1]:,.2f} "
                "(долив или вывод). «Доходность по факту» делит комиссии за весь срок на "
                "новый капитал, поэтому сразу после переноса она занижена — смотри на "
                "комиссии за сутки и на «Теряешь в день»."
            )

    # Позиции в протокольных хранилищах читаются из индексатора, а не с цепи: если
    # ключ не подхватился (Cloud), блок молча терял бы строку — говорим об этом.
    if amm_now.get("reason"):
        st.caption(
            f"Позиции в протоколах (vfat и подобные) не прочитаны: {amm_now['reason']} "
            "Это единственный источник, который ходит в индексатор, поэтому ему нужен ключ "
            "и в облаке: Streamlit → Settings → Secrets → ZERION_API_KEY (значение — из "
            "локального .env). После сохранения приложение перезапустится само."
        )

    # --- наблюдатель за диапазоном: границы, расстояние и цена простоя ---------
    def _since_msk(value: str | None) -> str:
        """Когда позиция вышла из диапазона, по МСК: час это или сутки — важно."""
        if not value:
            return "—"
        try:
            return (datetime.fromisoformat(str(value))
                    .astimezone(timezone(timedelta(hours=3))).strftime("%d.%m %H:%M МСК"))
        except ValueError:
            return str(value)

    st.markdown("**Наблюдатель за диапазоном**")
    _w_states = watch_positions([p for p in farm_live if p.get("kind") != "amm"],
                                load_farm_history())
    _w_prev = (watch_load_state().get("positions") or {})
    _near = [s for s in _w_states if s["status"] == "у границы"]
    _out = [s for s in _w_states if s["status"] == "вне диапазона"]

    if _out:
        _where = "; ".join(f"{s['label']} (вне с {_since_msk((_w_prev.get(s['key']) or {}).get('since'))})"
                           for s in _out)
        st.error(
            f"Вне диапазона: {_where}. Комиссии не начисляются — решение за тобой: "
            "ждать возврата цены или переставить полосу."
        )
    elif _near:
        _first = min(_near, key=lambda s: s["nearest_pct"])
        st.warning(
            f"У границы: {_first['label']} — до {_first['nearest']} границы "
            f"{_first['nearest_pct']:.1f}%. За границей комиссии встанут."
        )
    else:
        st.caption("Все позиции в диапазоне, ни одна не подошла к границе ближе 5%.")

    _w_table = pd.DataFrame([
        {
            "Пул": s["label"],
            "Статус": s["status"],
            "Цена": (f"${s['price']:,.2f}" if s["price"] and s["price"] >= 1
                     else (f"${s['price']:.4f}" if s["price"] else "—")),
            "Полоса": (f"${s['lower']:,.0f}–${s['upper']:,.0f}".replace(",", " ")
                       if s["lower"] and s["upper"] else "—"),
            "До нижней": f"{s['to_lower']:+.1f}%" if s["to_lower"] is not None else "—",
            "До верхней": f"{s['to_upper']:+.1f}%" if s["to_upper"] is not None else "—",
            "Теряешь в день": (f"${s['rate_per_day']:,.4f}" if s["rate_per_day"]
                               else "—"),
        }
        for s in _w_states
    ])
    st.dataframe(_w_table, hide_index=True, width="stretch")
    st.caption(
        "Отрицательное расстояние — цена уже за границей на столько процентов. "
        "«Теряешь в день» — темп комиссий по истории замеров: столько позиция "
        "перестаёт зарабатывать, пока стоит вне полосы. Проверка идёт на сервере "
        "каждый час, в Telegram приходит одна строка при выходе из диапазона, "
        "подходе к границе (ближе 5%) и возврате внутрь; пока позиция вне "
        "диапазона, напоминание повторяется не чаще раза в 12 часов. "
        "Диапазоны выставляешь ты — исполнения сделок здесь нет."
    )

# Комиссии по дням: разница между замерами scripts/farm_track.py (09:00).
_hist_records = load_farm_history()
_fee_rows = farm_daily_fees(_hist_records, FARM_VENUES, since=FARM_STATS_SINCE)
if _fee_rows:
    _fee_df = pd.DataFrame([
        {
            "День": f"{r['date'][8:10]}.{r['date'][5:7]}",
            "Дата": r["date"],
            "Позиция": r["label"],
            "Комиссии": r["per_day"],
            # Доля от вклада за сутки: у мелкой позиции столбик в долларах рядом с
            # крупной визуально равен нулю, а в процентах видно, кто сколько даёт.
            "Доля, %/день": (r["per_day"] / r["capital_usd"] * 100
                             if r["capital_usd"] else None),
            "Интервал, дн": round(r["days"], 2),
            "Всего за интервал": r["delta"],
            "Капитал": round(r["capital_usd"], 2),
        }
        for r in _fee_rows
    ])
    _fee_series = sorted(set(_fee_df["Позиция"]))
    _last_date = max(r["date"] for r in _fee_rows)
    _last_per_day = sum(r["per_day"] for r in _fee_rows if r["date"] == _last_date)
    _avg = sum(r["per_day"] for r in _fee_rows) / len(_fee_rows)
    _week_edge = datetime.fromisoformat(_last_date)
    _week = [r["per_day"] for r in _fee_rows
             if (datetime.fromisoformat(r["date"]) - _week_edge).days > -7]
    f1, f2, f3 = st.columns(3)
    f1.metric("Комиссии за последние сутки", f"${_last_per_day:,.4f}",
              f"{_last_date[8:10]}.{_last_date[5:7]}", delta_color="off")
    f2.metric("В среднем в сутки", f"${_avg:,.4f}",
              f"замеров: {len(_fee_rows)}", delta_color="off")
    f3.metric("За последние 7 дней", f"${sum(_week):,.4f}",
              f"позиций: {len(_fee_series)}", delta_color="off")

    # Доллары или доля от вклада: сравнивать позиции разного размера честнее в
    # процентах, а абсолютные деньги нужны, когда смотришь, сколько капает всего.
    _unit = st.radio("Что показывать на графике", ("$ за сутки", "% от вклада"),
                     horizontal=True, label_visibility="collapsed", key="farm_fee_unit")
    _by_share = _unit.startswith("%")
    _field = "Доля, %/день" if _by_share else "Комиссии"
    _axis = "Доля вклада, % за сутки" if _by_share else "Комиссии, $ за сутки"
    st.altair_chart(
        alt.Chart(_fee_df)
        .mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3, size=18)
        .encode(
            x=alt.X("День:O", axis=alt.Axis(labelAngle=0, title=None, labelOverlap=True)),
            xOffset=alt.XOffset("Позиция:N", sort=_fee_series),
            y=alt.Y(f"{_field}:Q", axis=alt.Axis(title=_axis, grid=True)),
            color=alt.Color("Позиция:N", sort=_fee_series,
                            legend=alt.Legend(title=None, orient="top", columns=2)),
            tooltip=[alt.Tooltip("Позиция:N", title="Позиция"),
                     alt.Tooltip("Дата:O", title="День"),
                     alt.Tooltip("Комиссии:Q", title="Комиссии за сутки, $", format=".5f"),
                     alt.Tooltip("Доля, %/день:Q", title="Доля вклада за сутки, %", format=".4f"),
                     alt.Tooltip("Всего за интервал:Q", title="Всего за интервал, $", format=".5f"),
                     alt.Tooltip("Интервал, дн:Q", title="Интервал, дней"),
                     alt.Tooltip("Капитал:Q", title="Капитал, $", format=".2f")],
        )
        .properties(height=220),
        use_container_width=True,
    )

    _sums = farm_fee_summary(_fee_rows)
    _sum_text = "; ".join(
        f"{s['label']} — ${s['per_day']:,.4f} в сутки"
        + (f" ({s['apr_pct']:.1f}% годовых на капитал ${s['capital_usd']:,.0f})" if s["apr_pct"] else "")
        for s in _sums
    )
    st.caption(
        "Комиссии по дням: разница между соседними замерами (09:00), делённая на число "
        "дней между ними — пропущенный день не превращается в двойной заработок, интервал "
        "виден в подсказке. Отрицательная разница отбрасывается: комиссии считаются как "
        "«собранные + накопленные» и только растут, падение означает пересборку позиции. "
        f"Средние: {_sum_text}. Первый замер после открытия позиции бара не даёт — "
        "у него нет предыдущего, чтобы вычесть. Учитываются замеры с "
        f"{FARM_STATS_SINCE[8:10]}.{FARM_STATS_SINCE[5:7]}.{FARM_STATS_SINCE[:4]}: "
        "до переноса денег в пул на позиции стояли единицы долларов, и доходность "
        "того периода к текущей отношения не имеет (период меняется в config.py)."
    )
else:
    st.caption(
        "Истории комиссий нет: суточная задача (09:00) записывает замер раз в день, "
        "и ряд появится здесь после второго замера."
    )

# ------------------------------------------------------------------ витрина блючип-пулов
@st.cache_data(ttl=21600, show_spinner=False)
def cached_blue_chips(limit: int, sort_by: str, selection: int = BLUE_SELECTION_VERSION) -> dict:
    """Витрина: DefiLlama (список ~11 МБ), кэш 6 часов.

    Параметр `selection` — версия правил отбора. Кэш Streamlit инвалидируется по
    аргументам и по коду самой функции, но не по коду вызванных модулей: без этой
    версии правка фильтра (например, удаление Solana) не меняла бы ключ кэша, и
    старый список показывался бы ещё 6 часов.

    При сбое сети отдаём последний снимок с диска: блок не должен пустеть из-за
    недоступности источника, а на этой машине она штатно отваливается.
    """
    try:
        rows = blue_select(blue_fetch_pools(), floors=BLUE_CHIPS["floors"],
                           limit=limit, sort_by=sort_by)
        if sort_by == "apyBase":  # снимок храним в основном режиме, остальное — вид
            blue_save_snapshot(rows)
        return {"rows": rows, "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "error": None}
    except Exception as exc:  # noqa: BLE001 — источник внешний, сбой штатен
        snap = blue_load_snapshot()
        rows = [r for r in snap["rows"] if r.get("chain") in BLUE_CHAINS]
        return {"rows": rows[:limit], "read_at": snap.get("read_at"),
                "stale": True, "error": f"{type(exc).__name__}: {exc}"[:160]}


anchor("nav-blue")
st.subheader("Витрина: лучшие блючип-пулы по реальному доходу")
st.caption(
    "Десятка лучших пулов, отобранных так, чтобы в списке не было приманок. "
    "Условия: оба токена пары — блючипы (BTC, ETH, HYPE, золото, токенизированные "
    "акции, стейблы), сеть крупная, TVL не меньше $10 млн — а для золота и акций "
    "$1 млн, для HYPE $5 млн, потому что там рынок ещё маленький и общий порог "
    "выкинул бы эти классы целиком. Плюс у пула должна быть торговля за сутки и "
    "данные о доходе от комиссий. На одну пару — один пул, лучший по выбранной "
    "метрике: иначе десятка строк уйдёт под ETH/USDC в разных тирах комиссии. "
    "Ранжирую по доходу от комиссий (apyBase), а не по эмиссии: награды токенами "
    "конечны и кончаются ровно тогда, когда ты только занёс деньги, поэтому они "
    "идут отдельной колонкой. Источник — DefiLlama (yields), кэш 6 часов."
)

_blue_cols = st.columns([2, 2, 1])
_blue_rows_n = _blue_cols[0].selectbox("Сколько строк", BLUE_CHIPS["rows"],
                                       index=BLUE_CHIPS["rows"].index(BLUE_CHIPS["default_rows"]))
_blue_sort_label = _blue_cols[1].selectbox("Ранжировать по", tuple(BLUE_SORTS.values()),
                                           index=0)
_blue_sort = next(k for k, v in BLUE_SORTS.items() if v == _blue_sort_label)
if _blue_cols[2].button("Перечитать", use_container_width=True,
                        help="Забыть кэш витрины и собрать список заново из источника"):
    cached_blue_chips.clear()
    st.rerun()
_blue = cached_blue_chips(int(_blue_rows_n), _blue_sort)
if _blue["error"]:
    _blue_read = str(_blue.get("read_at") or "")
    _blue_when = (f"{_blue_read[8:10]}.{_blue_read[5:7]} {_blue_read[11:16]} UTC"
                  if len(_blue_read) >= 16 else "время неизвестно")
    st.warning(
        f"Свежие данные не пришли ({_blue['error']}) — показываю последний снимок "
        f"({_blue_when})."
        if _blue.get("rows") else
        f"Данные DefiLlama не пришли: {_blue['error']}"
    )

if _blue.get("rows"):
    _own_pairs = {str(p.get("pair") or "").replace("/", "-").upper() for p in farm_live}
    _blue_df = pd.DataFrame([
        {
            "Пара": r["pair"],
            "Инструмент": r["instrument"],
            "Сеть": r["chain"],
            "Протокол": r["project"],
            "TVL": f"${r['tvl'] / 1e6:,.1f} млн".replace(",", " ") if r["tvl"] >= 1e6 else f"${r['tvl']:,.0f}",
            "Доход от комиссий": f"{r['apy_base']:,.2f}%".replace(",", " ") if r["apy_base"] is not None else "—",
            "Награды": f"{r['apy_reward']:,.2f}%" if r["apy_reward"] else "нет",
            "Средняя 30 дней": f"{r['apy_mean30d']:,.1f}%" if r["apy_mean30d"] is not None else "—",
            "Пометка": "аномальные данные" if r.get("flagged") else "",
            "Объём 24ч": f"${r['volume_24h'] / 1e6:,.1f} млн".replace(",", " ") if r["volume_24h"] >= 1e6 else f"${r['volume_24h']:,.0f}",
            "Моя пара": "да" if str(r["instrument"]).split(" · ")[0].upper() in _own_pairs else "",
            "Разбор": r["url"],
        }
        for r in _blue["rows"]
    ])
    st.dataframe(
        _blue_df, hide_index=True, width="stretch",
        column_config={"Разбор": st.column_config.LinkColumn("Разбор", display_text="DefiLlama")},
    )
    st.caption(
        "«Доход от комиссий» — то, что пул действительно платит с оборота. "
        "«Средняя 30 дней» показывает устойчивость: если она в разы ниже текущей, "
        "сегодняшняя цифра — всплеск, а не режим. «Пометка» — источник считает "
        "данные пула аномальными: такие строки я не выбрасываю, потому что среди "
        "них как раз твои пары (Base и Arbitrum WETH/USDC), но относиться к их "
        "процентам надо как к заявке, а не как к факту: проверять на месте. "
        "Узкий диапазон даст больше процентов, но и чаще будет выходить из полосы: "
        "у концентрированной ликвидности доходность и риск простоя — одно и то же число."
    )
else:
    st.caption("Витрина пуста: данных нет ни в сети, ни в последнем снимке.")


# ------------------------------------------------------------------ Merkl: где платят
@st.cache_data(ttl=3600, show_spinner=False)
def cached_merkl(amount: float, action: str, floor: float, affordable: bool,
                 sort_by: str, rows_n: int,
                 selection: int = MERKL_SELECTION_VERSION) -> dict:
    """Кампании Merkl по активам Сергея. Кэш час, версия правил — в ключе.

    `selection` — версия правил отбора: кэш Streamlit не видит правок в модуле
    merkl.py, и без этого аргумента список жил бы по старым правилам (так Solana
    оставалась в витрине после удаления).

    При сбое сети отдаём последний снимок: пустой блок читается как «не платят
    нигде», и это неверный вывод из недоступности источника.
    """
    try:
        opps = merkl_fetch_live()
        _df, _total, _stamp, _err = cached_portfolio()
        hold = merkl_holdings_by_class(_df.to_dict("records"))
        _code = MERKL_ACTION_LABELS.get(action)
        actions = (_code,) if _code else None
        rows = merkl_select(opps, hold, actions=actions, amount=amount, min_tvl=floor,
                            affordable_only=affordable, limit=rows_n)
        counts = merkl_by_asset(opps, min_tvl=floor)
        result = {"rows": rows, "counts": counts, "holdings": hold,
                  "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "error": None}
        if sort_by == "campaign":
            merkl_save_snapshot(rows)
        return result
    except Exception as exc:  # noqa: BLE001 — источник внешний, сбой штатен
        snap = merkl_load_snapshot()
        return {"rows": snap["rows"][:rows_n], "counts": {}, "holdings": {},
                "read_at": snap.get("read_at"), "stale": True,
                "error": f"{type(exc).__name__}: {exc}"[:160]}


anchor("nav-merkl")
st.subheader("Где платят за то, что у тебя уже есть (Merkl)")

_merkl_cols = st.columns([2, 2, 1, 1])
_merkl_action = _merkl_cols[0].selectbox("Что нужно сделать", tuple(MERKL_ACTION_LABELS))
_merkl_floor = _merkl_cols[1].selectbox(
    "Минимальный TVL пула", MERKL["floors"],
    format_func=lambda v: f"${v / 1e3:,.0f} тыс".replace(",", " "),
    index=MERKL["floors"].index(MERKL["min_tvl"]))
_merkl_affordable = _merkl_cols[2].checkbox(
    "Только своё", value=True,
    help="Оставить кампании, куда можно зайти тем, что уже лежит на кошельке, — без покупок")
_merkl_sort_label = _merkl_cols[3].selectbox("Считать", tuple(MERKL_SORTS.values()))
_merkl_sort = next(k for k, v in MERKL_SORTS.items() if v == _merkl_sort_label)

_merkl_amounts = st.columns([2, 2, 1, 1])
_merkl_amount = _merkl_amounts[0].select_slider(
    "Сколько заношу, $", options=list(MERKL["amounts"]),
    value=float(MERKL["amount_default"]))
_merkl_rows_n = _merkl_amounts[1].selectbox("Сколько строк", MERKL["rows"],
                                            index=MERKL["rows"].index(MERKL["default_rows"]))
if _merkl_amounts[2].button("Перечитать", use_container_width=True,
                            help="Забыть кэш и спросить Merkl заново"):
    cached_merkl.clear()
    st.rerun()

_merkl = cached_merkl(float(_merkl_amount), _merkl_action, float(_merkl_floor),
                      bool(_merkl_affordable), _merkl_sort, int(_merkl_rows_n))
if _merkl.get("error"):
    _merkl_when = str(_merkl.get("read_at") or "")[:16].replace("T", " ")
    st.warning(
        f"Merkl не ответил ({_merkl['error']}) — показываю последний снимок ({_merkl_when} UTC)."
        if _merkl.get("rows") else f"Merkl не ответил: {_merkl['error']}"
    )

if _merkl.get("rows"):
    _merkl_df = pd.DataFrame([
        {
            "Что делать": r["need"],
            "Сеть": r["chain"],
            "Протокол": r["protocol"] or "—",
            "Что требуется": r["what"],
            "Платят": r["pays"],
            "APR": f"{r['apr']:,.1f}%".replace(",", " "),
            "TVL": f"${r['tvl'] / 1e6:,.1f} млн".replace(",", " ") if r["tvl"] >= 1e6 else f"${r['tvl'] / 1e3:,.0f} тыс".replace(",", " "),
            "До конца": f"{r['ends_label']} ({r['days_left']:.0f} дн)" if r["ends_label"] else "—",
            "За кампанию": f"${r['per_campaign']:,.2f}",
            "В пересчёте на год": f"${r['per_year']:,.0f}".replace(",", " "),
            "Мои $": f"${r['mine_usd']:,.0f}".replace(",", " ") if r["mine_usd"] > 0 else "—",
            "Разбор": r["url"],
        }
        for r in _merkl["rows"]
    ])
    st.dataframe(
        _merkl_df, hide_index=True, width="stretch",
        column_config={
            "Разбор": st.column_config.LinkColumn("Разбор", display_text="Merkl"),
            "APR": st.column_config.TextColumn("APR", help="Награды кампании, приведённые к её TVL"),
            "За кампанию": st.column_config.TextColumn(
                "За кампанию", help="Что реально дойдёт до конца кампании на указанную сумму"),
            "В пересчёте на год": st.column_config.TextColumn(
                "В пересчёте на год", help="Тот же доход, растянутый на год: сравнивать с другими строками"),
        },
    )
    st.caption(
        "Годовые проценты у кампаний обманчивы, поэтому в таблице два числа: «За кампанию» — "
        "сколько дойдёт на указанную сумму до её конца, и «В пересчёте на год» — та же скорость, "
        "растянутая на год. Пример из живых данных: Looputo на Ethereum даёт 110% годовых, но "
        "кампания кончается через 10 дней, поэтому на $250 это ~$8, а не $275. "
        "Доход считается на твой размер, а не на TVL пула: награды делятся пропорционально "
        "депозиту, поэтому в пул на $3 000 сумма в $500 входит с заметным размытием (колонка «APR» — "
        "до твоего входа). «Платят» — разбор награды в долях: у того же Looputo Merkl пишет «LOP + wETH», "
        "а в деньгах это чистый wETH, потому что 2,5 млн LOP стоят ноль; поэтому рядом с тикером — "
        "доля в сумме, и «держать» означает именно баланс в кошельке (токен в лендинге не считается). "
        "Если у кампании TVL меньше порога, её просто нет в списке: 200% на пуле в $50 тыс — "
        "это не доходность, а невозможность выйти."
    )
elif not _merkl.get("error"):
    _merkl_hold = _merkl.get("holdings") or {}
    _merkl_zero = [c for c, usd in _merkl_hold.items()
                   if usd >= 5 and not (_merkl.get("counts") or {}).get(c, 0)]
    st.info(
        "Сейчас за это не платят: под фильтр не подошла ни одна кампания. "
        + (f"По активам {', '.join(sorted(_merkl_zero))} кампаний нет вообще. " if _merkl_zero else "")
        + "Попробуй снять «Только своё» или опустить порог TVL."
    )
else:
    st.caption("Данных нет ни в сети, ни в последнем снимке.")

if _merkl.get("counts"):
    _merkl_mine = {c: n for c, n in _merkl["counts"].items()
                   if (_merkl.get("holdings") or {}).get(c, 0) >= 5}
    _merkl_line = " · ".join(
        f"{c} {n}" if n else f"{c} — ничего"
        for c, n in sorted(_merkl_mine.items(), key=lambda kv: -(kv[1] or 0))
    )
    st.caption(f"Кампаний по моим активам: {_merkl_line}.")

# ------------------------------------------------------------------ сравнение пулов
anchor("nav-pools")
st.subheader("Где та же полоса даёт больше: доходность на единицу ликвидности")
st.caption(
    "APR пула и TVL на этот вопрос не отвечают: комиссии платят за ликвидность, "
    "а не за капитал, и полоса шириной 900–1800 собирает комиссии хуже узкой. "
    "На одну и ту же полосу доля ликвидности на доллар одинакова в любом пуле — "
    "поэтому пулы сравниваются по ставке «$ комиссий на единицу ликвидности в день» "
    "и пересчёту на полосу позиции. Данные — индексатор Revert, окно 30 дней."
)

CHAIN_NAMES = {1: "Ethereum", 56: "BNB", 137: "Polygon", 8453: "Base",
               42161: "Arbitrum", 4663: "Robinhood Chain"}

_eth_now = float((quotes.get("ETH") or {}).get("price") or 1471.0)
pc1, pc2, pc3 = st.columns([1, 1, 1])
with pc1:
    cmp_price = st.number_input(
        "Цена ETH, $", min_value=1.0, max_value=100000.0,
        value=float(_eth_now), step=10.0,
        help="Подставляется из CoinMarketCap. От неё зависит доля полосы «в работе».",
    )
with pc2:
    cmp_low = st.number_input(
        "Нижняя граница полосы, $", min_value=1.0, max_value=100000.0,
        value=float(POOL_COMPARE["range"][0]), step=10.0,
    )
with pc3:
    cmp_high = st.number_input(
        "Верхняя граница полосы, $", min_value=1.0, max_value=100000.0,
        value=float(POOL_COMPARE["range"][1]), step=10.0,
    )

if cmp_low >= cmp_high:
    st.warning("Нижняя граница должна быть меньше верхней — иначе полосы нет.")
elif not (cmp_low <= cmp_price <= cmp_high):
    st.warning(
        f"Цена ${cmp_price:,.0f} вне полосы {cmp_low:,.0f}–{cmp_high:,.0f}: позиция в "
        "такой полосе сейчас лежала бы вся в одном активе и комиссий не получала."
    )
else:
    # Параметры реальной позиции: её полоса в тиках и ликвидность L. По ним и
    # считается бэктест — та же позиция, поставленная в каждый из пулов.
    live_pos = None
    for candidate in farm_now.get("live") or []:
        if candidate.get("pair") == "ETH/USDG" or live_pos is None:
            live_pos = candidate
        if candidate.get("pair") == "ETH/USDG":
            break
    position_key = None
    if live_pos:
        d0, d1 = int(live_pos.get("decimals0") or 18), int(live_pos.get("decimals1") or 6)
        pos_low = pools_price_from_tick(live_pos["tick_lower"], d0, d1)
        pos_high = pools_price_from_tick(live_pos["tick_upper"], d0, d1)
        pos_liq = pools_liquidity(live_pos.get("price_quote") or cmp_price, pos_low, pos_high,
                                  live_pos["amount0"], live_pos["amount1"])
        if pos_liq:
            position_key = (int(live_pos["tick_lower"]), int(live_pos["tick_upper"]),
                            float(pos_liq), float(live_pos["capital_usd"]), d0, d1)

    pools_now = cached_pools(cmp_price, cmp_low, cmp_high, position_key)
    pc_read, pc_btn = st.columns([3, 1], vertical_alignment="bottom")
    with pc_read:
        st.caption(
            "Индексатор Revert прочитан: "
            + (datetime.fromisoformat(pools_now["read_at"]).astimezone().strftime("%H:%M:%S")
               if pools_now.get("read_at") else "нет данных")
            + f". Полоса: {cmp_low:,.0f}–{cmp_high:,.0f} при ETH ${cmp_price:,.0f}; "
            f"ликвидности на $1 — {(pools_now.get('per_dollar') or 0):.5f}."
        )
        if position_key:
            st.caption(
                f"Моя позиция для бэктеста: тики {position_key[0]:,}…{position_key[1]:,}, "
                f"ликвидность L={position_key[2]:.2f}, капитал ${position_key[3]:,.2f} — "
                "эта же позиция проигрывается в каждом пуле ниже."
            )
    with pc_btn:
        if st.button("Перечитать пулы", use_container_width=True,
                     help="Забыть кэш и заново спросить индексатор Revert"):
            cached_pools.clear()
            st.rerun()

    if not pools_now["rows"]:
        st.info(
            "Индексатор не ответил: "
            + (pools_now["reason"] or "нет данных")
            + ". Числа не подставляю — перечитаю по кнопке."
        )
    else:
        def _apr(row: dict, window: int) -> float | None:
            """Доходность позиции по окну: бэктест, а без него — норма пула."""
            backtest = (row.get("backtest") or {}).get(window) or {}
            if backtest.get("apr_pct") is not None:
                return backtest["apr_pct"]
            return (row.get("apr_windows") or {}).get(window)

        def _pct(value: float | None) -> str:
            return f"{value:.1f}%" if value is not None else "—"

        home_rows = [r for r in pools_now["rows"] if r["chain_id"] == POOL_COMPARE["home_chain_id"]]
        home_best = home_rows[0] if home_rows else None
        overall_best = pools_now["best"]

        m1, m2, m3 = st.columns(3)
        if overall_best and _apr(overall_best, 30) is not None:
            m1.metric(
                "Лучший пул, моя позиция за 30 дн", _pct(_apr(overall_best, 30)),
                f"{CHAIN_NAMES.get(overall_best['chain_id'], overall_best['chain_id'])} · "
                f"{overall_best['pair']} {overall_best['fee_pct']:g}%", delta_color="off",
            )
        if home_best and _apr(home_best, 30) is not None:
            m2.metric(
                "Моя цепь, лучший тир за 30 дн", _pct(_apr(home_best, 30)),
                f"{home_best['pair']} {home_best['fee_pct']:g}%", delta_color="off",
            )
        if farm_now.get("apr_pct") is not None:
            _live_days = max((p["days"] for p in farm_now["live"]), default=0.0)
            m3.metric(
                "Моя позиция по факту", f"{farm_now['apr_pct']:.1f}%",
                f"за {_live_days:.1f} дн, с цепи", delta_color="off",
            )

        pool_table = pd.DataFrame([
            {
                "Пул": ("◆ " if r["chain_id"] == POOL_COMPARE["home_chain_id"] else "")
                        + r["pair"],
                "Сеть": CHAIN_NAMES.get(r["chain_id"], str(r["chain_id"])),
                "Тир": f"{r['fee_pct']:g}%",
                **{f"{window} дн": _pct(_apr(r, window)) for window in POOL_WINDOWS},
                "В диапазоне, 30 дн": (
                    f"{(r['backtest'] or {}).get(30, {}).get('in_range_days', '—')}/30"
                    if r.get("backtest") else "—"),
                "Комиссии 30д": f"${r['fees']:,.0f}",
                "Объём 30д": f"${r['volume']:,.0f}",
                "TVL": f"${r['avg_tvl']:,.0f}",
            }
            for r in pools_now["rows"][:14]
        ])
        st.dataframe(pool_table, hide_index=True, width="stretch")
        st.caption(
            "◆ — моя цепь. Колонки 7/30/90/180 дн — это **моя позиция**, проигранная по "
            "дневной истории каждого пула: день внутри полосы → позиции достаётся её доля "
            "комиссий дня, день вне полосы → ноль. «В диапазоне» показывает, сколько из "
            "30 дней позиция вообще зарабатывала. Комиссии и оборот — за 30 дней."
            if position_key else
            "◆ — моя цепь. Живой позиции на цепи не нашлось, поэтому колонки 7/30/90/180 дн "
            "показывают норму самого пула на полосу такой ширины, а не бэктест позиции."
        )
        st.caption(
            f"Пулы с оборотом меньше ${POOL_MIN_VOLUME:,.0f} за окно не показываю — там ставка "
            "держится на единичных сделках и на следующий день рассыпается."
        )

        if home_rows:
            rate = home_rows[0]["per_l_day"]
            preset_rows = []
            for low, high in POOL_COMPARE["presets"]:
                apr = pools_apr(rate, cmp_price, float(low), float(high))
                preset_rows.append({
                    "Полоса": f"{low:,.0f}–{high:,.0f}",
                    "Годовых в моём пуле": f"{apr:.1f}%" if apr is not None else "—",
                    "Ликвидности на $1": f"{(pools_per_dollar(cmp_price, float(low), float(high)) or 0):.5f}",
                })
            st.caption(
                "Что даёт сужение полосы в моём пуле при той же ставке на единицу "
                "ликвидности (ставка взята из лучшего тира моей цепи)."
            )
            st.dataframe(pd.DataFrame(preset_rows), hide_index=True, width="stretch")
            st.caption(
                "Это верхняя граница, а не обещание: узкая полоса платит больше, только "
                "пока цена внутри, а за краем комиссий нет вовсе."
            )

# ------------------------------------------------------------------ сценарий ETH
anchor("nav-scenario")
st.subheader("Сценарий: ETH и BTC падают")
st.caption(
    "HF = HF × (1 − падение × доля крипто-части залога). Оба актива считаются "
    "падающими на одинаковый процент, долг — неизменным."
)

eth_price_default = float((quotes.get("ETH") or {}).get("price") or 1700.0)
btc_price_default = float((quotes.get("BTC") or {}).get("price") or 60000.0)
sc1, sc2 = st.columns([1, 3])
with sc1:
    eth_price = st.number_input(
        "Текущая цена ETH", min_value=1.0, value=eth_price_default, step=10.0,
        help="Подставляется из CoinMarketCap, можно поправить вручную.",
    )
    btc_price = st.number_input(
        "Текущая цена BTC", min_value=1.0, value=btc_price_default, step=100.0,
        help="В таблице BTC падает на тот же процент, что и ETH.",
    )
    eth_share_pct = st.slider(
        "Доля крипто-части в залоге, %", min_value=10, max_value=100, value=80, step=5,
        help="По факту в залоге Aave: wstETH + WETH ≈ 79%, WBTC ≈ 21% — отсюда 80%. "
             "Если половина залога в стейблах — поставь ~50%.",
    )

with sc2:
    try:
        rows = eth_shock_table(hf, eth_price, btc_price, eth_share_pct / 100)
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    except Exception as exc:  # блок не должен ронять всю страницу
        st.error(f"Сценарий не посчитался: {exc}")

    crit = critical_drops(hf, eth_share_pct / 100)
    parts = []
    for target, label in ((1.5, "HF 1.5"), (1.4, "HF 1.4"), (1.0, "ликвидации")):
        value = crit.get(f"hf_{target}")
        if value is None:
            continue
        parts.append(f"{label} — падение на {value:.0f}%" if value > 0 else f"{label} — уже пройден")
    note = " · ".join(parts)
    st.caption(
        f"До {note}. При доле крипто-части {eth_share_pct}% остальное в залоге "
        "(стейблы) считается устойчивым."
    )

    chart = pd.DataFrame(
        {
            "Падение ETH, %": [10, 20, 30, 40, 50],
            "HF": [hf_after_drop(hf, d, eth_share_pct / 100) for d in (10, 20, 30, 40, 50)],
        }
    ).set_index("Падение ETH, %")
    st.line_chart(chart, height=260)

# ------------------------------------------------------------------ DCA-калькулятор
anchor("nav-dca")
st.subheader("DCA-калькулятор: ETH и BTC")
st.caption(
    "Уровни — падение от стартовой цены. Бюджет делится между уровнями, уровень "
    "считается сработавшим, если текущая цена уже ниже его цены."
)

dca_asset = st.radio("Актив", ("ETH", "BTC"), horizontal=True, key="dca_asset")
dca_live = float(
    (quotes.get(dca_asset) or {}).get("price") or (1700.0 if dca_asset == "ETH" else 60000.0)
)

d1, d2 = st.columns([1, 2])
with d1:
    dca_anchor = st.radio(
        "Якорь для уровней", ("текущая цена", "цена на 1-е число", "своя"),
        key="dca_anchor",
        help="От чего отсчитываем уровни. Скользящий якорь (цена на 1-е число) "
             "надо обновлять каждый месяц — тогда уровни всегда впереди рынка.",
    )
    if dca_anchor == "текущая цена":
        dca_start = round(dca_live, 2)
        st.caption(f"Якорь: текущая цена, ${dca_start:,.0f}")
    elif dca_anchor == "цена на 1-е число":
        dca_start = st.number_input(
            "Цена на 1-е число, $", min_value=1.0, value=round(dca_live, 2),
            step=10.0, key="dca_month_start",
        )
    else:
        dca_start = st.number_input(
            "Своя стартовая цена, $", min_value=1.0, value=round(dca_live * 1.2, 2),
            step=10.0, key="dca_custom_start",
        )
    dca_current = st.number_input(
        "Текущая цена", min_value=1.0, value=round(dca_live, 2), step=10.0,
        key="dca_current",
    )
    dca_budget = st.number_input(
        "Средства, $", min_value=1.0, value=1000.0, step=50.0, key="dca_budget"
    )
    dca_scheme = st.selectbox("Распределение бюджета", list(SCHEMES), key="dca_scheme")
    dca_levels_raw = st.text_input(
        "Уровни докупки, %", value="10, 20, 30, 50, 70", key="dca_levels"
    )

with d2:
    drops = parse_levels(dca_levels_raw)
    if not drops:
        st.error("Укажи хотя бы один уровень, например: 10, 20, 30, 50, 70")
    else:
        try:
            plan = dca_plan(dca_start, dca_current, dca_budget, drops, dca_scheme)
        except Exception as exc:
            st.error(f"Не посчитать: {exc}")
            plan = None

        if plan:
            hit = sum(1 for l in plan["levels"] if l["passed"])
            m1, m2, m3 = st.columns(3)
            m1.metric("Купить сейчас", f"${plan['spend_now']:,.0f}", f"{hit} из {len(plan['levels'])} уровней")
            m2.metric("Резерв", f"${plan['reserve']:,.0f}", "остаётся на докупки", delta_color="off")
            m3.metric("Средняя цена", f"${plan['avg_price']:,.0f}", "если сработают все", delta_color="off")

            table = pd.DataFrame(
                [
                    {
                        "Уровень": f"−{l['drop_pct']:.0f}%",
                        "Цена": f"${l['price']:,.0f}",
                        "Статус": "купить сейчас" if l["passed"] else f"ждём ещё −{l['distance_pct']:.0f}%",
                        "Сумма": f"${l['allocation']:,.0f}",
                        "Количество": f"{l['qty']:,.4f} {dca_asset}",
                        "Доля бюджета": f"{l['share_pct']:.0f}%",
                    }
                    for l in plan["levels"]
                ]
            )
            st.dataframe(table, hide_index=True, width="stretch")
            st.caption(
                f"Просадка от стартовой цены: {plan['current_drop_pct']:+.1f}%. "
                f"Если сработают все уровни — {plan['qty_total']:,.4f} {dca_asset} "
                f"по средней ${plan['avg_price']:,.0f}."
            )

# ------------------------------------------------------------------ GM-калькулятор
anchor("nav-gm")
st.subheader("GM-калькулятор: BTC и ETH")
st.caption(
    "Как в таблице: уровни считаются от базовой цены актива, доли берутся из схемы "
    "(по умолчанию 10/10/12/13/15/15/10/5 — продаётся 90% позиции). Переключатель "
    "направления строит лестницу вниз или вверх."
)

gc1, gc2, gc3 = st.columns([1, 1, 1])
with gc1:
    gm_dir = st.radio("Направление", ("падение", "рост"), horizontal=True, key="gm_dir")
with gc2:
    gm_scheme = st.selectbox("Схема продаж", GM_SCHEMES, key="gm_scheme")
with gc3:
    if gm_scheme == "моя схема":
        gm_levels = list(GM_PRESETS["моя схема"]["levels"])
        st.caption("Уровни 10…80%")
    else:
        gm_levels = parse_levels(
            st.text_input("Уровни, %", value="10, 30, 50, 70", key="gm_levels")
        )


def gm_table(
    base_price: float,
    qty: float,
    direction: str,
    scheme: str,
    levels: list[float],
    asset: str,
) -> pd.DataFrame:
    """Таблица продаж в формате исходной: уровень, цена, доля, продать, остаток."""
    plan = gm_ladder(base_price, base_price, qty, levels, direction, scheme)
    level_col = "Падение" if direction == "падение" else "Рост"
    price_col = f"Цена {asset}"
    sign = "−" if direction == "падение" else "+"

    rows = [
        {
            level_col: f"{sign}{r['level']:.0f}%",
            price_col: f"${r['price']:,.0f}",
            "Доля": f"{r['share_pct']:.0f}%",
            "Продать": f"{r['sell_qty']:,.2f}",
            "Остаток": f"{r['remaining']:,.2f}",
        }
        for r in plan["rows"]
    ]
    last = plan["rows"][-1]
    rows.append(
        {
            level_col: "Итого",
            price_col: "",
            "Доля": f"{last['cumulative_pct']:.0f}%",
            "Продать": f"{last['sold_cum']:,.2f}",
            "Остаток": f"{last['remaining']:,.2f}",
        }
    )
    return pd.DataFrame(rows)


gb, ge = st.columns(2)

with gb:
    btc_base = st.number_input(
        "Цена BTC, $", min_value=1.0, value=80000.0, step=1000.0, key="gm_btc_base"
    )
    btc_qty = st.number_input(
        "GM-BTC, токенов", min_value=0.0001, value=80.0, step=1.0, key="gm_btc_qty"
    )
    if gm_levels:
        st.dataframe(
            gm_table(btc_base, btc_qty, gm_dir, gm_scheme, gm_levels, "BTC"),
            hide_index=True, width="stretch",
        )
    else:
        st.error("Укажи хотя бы один уровень")

with ge:
    eth_base = st.number_input(
        "Цена ETH, $", min_value=1.0, value=2500.0, step=50.0, key="gm_eth_base"
    )
    eth_qty = st.number_input(
        "GM-ETH, токенов", min_value=0.0001, value=94.3, step=0.1, key="gm_eth_qty"
    )
    if gm_levels:
        st.dataframe(
            gm_table(eth_base, eth_qty, gm_dir, gm_scheme, gm_levels, "ETH"),
            hide_index=True, width="stretch",
        )

# ------------------------------------------------------------------ ключевые точки
anchor("nav-levels")
st.subheader("Ключевые точки: цены, за которыми следим")
st.caption(
    "Точки из разделов DCA и GM: DCA докупает на просадке, GM сокращает риск. "
    f"Проверяются автоматически каждые {int(KEY_LEVELS['check_every_min'])} минут — когда цена "
    "доходит до точки, приходит сообщение в Telegram, а здесь показывается следующая. "
    "Цена — из CoinMarketCap, при сбое — из DeFiLlama."
)

_level_state = levels_merge(levels_load(), KEY_LEVELS)
_level_ids = tuple(sorted({str(ladder["asset"]): LEVEL_ASSET_IDS.get(str(ladder["asset"]), 0)
                           for ladder in levels_ladders(KEY_LEVELS)
                           if LEVEL_ASSET_IDS.get(str(ladder["asset"]))}.items()))
_level_prices, _level_source, _level_error = cached_level_prices(_level_ids)

if not _level_prices:
    st.warning(
        "Цены не подтянулись: " + (_level_error or "нет данных")
        + ". Точки показать не могу — числа не выдумываю."
    )
else:
    _state_age = levels_load_file().get("updated_at") or ""
    st.caption(
        f"Цена: {_level_source}. Состояние обновлено "
        + (_state_age[:16].replace("T", " ") + " UTC" if _state_age else "—")
        + f"; слежение каждые {int(KEY_LEVELS['check_every_min'])} минут."
    )
    _rows = levels_view(_level_prices, _level_state)
    st.dataframe(
        pd.DataFrame([
            {
                "План": row["title"],
                "Актив": row["asset"],
                "Сейчас": f"${row['price']:,.0f}" if row["price"] else "—",
                "Ближайшая точка": (f"${float(row['target']['price']):,.0f}"
                                    if row["target"] else "лестница пройдена"),
                "До неё": (f"−{row['distance_pct']:.1f}%" if row["distance_pct"] is not None
                           and row["distance_pct"] > 0 else
                           ("цена уже ниже" if row["distance_pct"] is not None else "—")),
                "Пройдено": f"{row['passed']} из {row['total']}",
                "Что это": row["note"],
            }
            for row in _rows
        ]),
        hide_index=True, width="stretch",
    )
    _fired = levels_history(_level_state)
    if _fired:
        st.caption("Сработавшие точки (свежие сверху):")
        st.dataframe(
            pd.DataFrame([
                {
                    "Когда": (str(point.get("triggered_at") or "")[:16].replace("T", " ") + " UTC"),
                    "План": point.get("title"),
                    "Точка": f"${float(point['price']):,.0f}",
                    "Цена срабатывания": (f"${float(point['triggered_price']):,.0f}"
                                          if point.get("triggered_price") else "—"),
                }
                for point in _fired
            ]),
            hide_index=True, width="stretch",
        )
    else:
        st.caption("Пока ни одна точка не срабатывала.")

# ------------------------------------------------------------------ месячный режим
anchor("nav-monthly")
st.subheader("Месячный режим: рынок + резерв")
st.caption(
    "Регулярная часть покупает по календарю и не зависит от цены. Резерв копится "
    "и тратится по уровням из плана выше — только на свободные деньги, не на те, "
    "что держат HF в Aave."
)

mc1, mc2 = st.columns([1, 2])
with mc1:
    m_budget = st.number_input(
        "Бюджет в месяц, $", min_value=1.0, value=500.0, step=50.0, key="m_budget"
    )
    m_share = st.slider(
        "Доля в рынок, %", min_value=0, max_value=100, value=70, step=5, key="m_share"
    )
    m_target = st.number_input(
        "Целевой резерв, $", min_value=0.0, value=1000.0, step=100.0, key="m_target",
        help="Размер снайперского резерва, который хочешь накопить под уровни.",
    )

with mc2:
    try:
        mp = monthly_plan(m_budget, m_share, m_target)
        t1, t2, t3 = st.columns(3)
        t1.metric("В рынок / мес", f"${mp['market_month']:,.0f}")
        t2.metric("В резерв / мес", f"${mp['reserve_month']:,.0f}")
        mt = mp["months_to_target"]
        t3.metric(
            "Резерв собран",
            f"{mt} мес" if mt else "—",
            f"цель ${m_target:,.0f}",
            delta_color="off",
        )

        monthly_table = pd.DataFrame(
            [
                {
                    "Месяц": r["month"],
                    "В рынок": f"${r['market']:,.0f}",
                    "В резерв": f"${r['reserve_month']:,.0f}",
                    "Резерв накоплен": f"${r['reserve_cum']:,.0f}",
                    "Потрачено всего": f"${r['spent_total']:,.0f}",
                }
                for r in mp["rows"]
            ]
        )
        st.dataframe(monthly_table, hide_index=True, width="stretch", height=300)

        if mp["reserve_month"] <= 0:
            st.warning("Доля в рынок 100%: резерв не копится, уровни останутся без денег.")
    except Exception as exc:
        st.error(f"Не посчитать месячный режим: {exc}")

# ------------------------------------------------------------------ портфель (живые цены CMC)
# (cached_portfolio объявлена выше, рядом с прочими кэшами: её вызывают и витрина
#  наград Merkl, а объявление ниже по файлу не видно из более раннего блока.)
def _msk_stamp(value: str | None) -> str:
    """Время CMC (UTC) → «25.11 14:20 МСК»."""
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(
            timezone(timedelta(hours=3))
        )
        return dt.strftime("%d.%m %H:%M МСК")
    except Exception:
        return str(value)


def _srez_age() -> str:
    """Насколько свежий он-чейн срез балансов."""
    hours = zerion_age_hours()
    if hours is None:
        return "нет среза"
    if hours < 1:
        return f"{int(hours * 60)} мин назад"
    if hours < 48:
        return f"{hours:.0f} ч назад"
    return f"{hours / 24:.0f} дн назад"


@st.fragment(run_every="3h")
def render_portfolio() -> None:
    raw, total, stamp, err = cached_portfolio()
    if err:
        st.warning(err)

    df, total = allocations(raw)

    anchor("nav-portfolio")
    head, b_price, b_bal = st.columns([3, 1.4, 1.4])
    head.subheader(f"Портфель по CoinMarketCap — ${total:,.0f}")
    b_price.button(
        "Обновить цены", on_click=cached_portfolio.clear, width="stretch",
        help="Перечитать цены CoinMarketCap и историю",
    )
    if b_bal.button(
        "Обновить балансы", width="stretch",
        help="Прочитать позиции с сети (Zerion), обновить количества и записать срез",
    ):
        try:
            fresh = zerion_snapshot(list(addresses))
            zerion_save(fresh)
            cached_portfolio.clear()
            st.rerun()
        except Exception as exc:
            st.error(f"Балансы не обновились: {exc}")
            if not get("ZERION_API_KEY"):
                st.info(
                    "Ключа Zerion в этом окружении нет: срез обновляется на компьютере "
                    "командой `python scripts/refresh_balances.py`, а сюда приезжает готовым файлом."
                )

    st.caption(
        f"Считается как количество × цена CMC, цены обновляются раз в 3 часа. "
        f"Данные на {_msk_stamp(stamp)}. "
        f"Количества: {int((df['source'] == 'он-чейн').sum())} позиций — он-чейн "
        f"(Zerion, срез {_srez_age()}), {int((df['source'] == 'вручную').sum())} — вручную из config.py."
    )

    _srez_hours = zerion_age_hours()
    if _srez_hours is not None and _srez_hours > BALANCES_MAX_AGE_H:
        st.warning(
            f"Срез балансов устарел ({_srez_age()}) — в колонке «Источник» числа с последнего "
            "известного состояния сети. Нажми «Обновить балансы»."
        )

    _excluded = zerion_load().get("excluded") or []
    if _excluded:
        st.caption(
            "Не входит в нетто-портфель: "
            + ", ".join(f"{e['symbol']} ({e['protocol']}) ${float(e['usd']):,.0f}" for e in _excluded)
            + " — пул с плечом, стоимость депозита не равна чистому активу."
        )

    left, right = st.columns([3, 2])
    with left:
        view = df.assign(
            Цена=df["price"].map(lambda x: f"${x:,.6f}" if x < 1 else f"${x:,.2f}"),
            Δ24ч=df["change_24h"].map(lambda x: f"{x:+.1f}%"),
            Стоимость=df["value"].map(lambda x: f"${x:,.2f}"),
            Доля=df["share_pct"].map(lambda x: f"{x:.1f}%"),
            Источник=df["source"],
        )[["token", "cluster", "chain", "Цена", "Δ24ч", "Стоимость", "Доля", "Источник"]]
        view.columns = ["Токен", "Кластер", "Сеть", "Цена", "Δ24ч", "Стоимость", "Доля", "Источник"]
        st.dataframe(view, hide_index=True, width="stretch", height=430)

    with right:
        limit = THRESHOLDS["pie_dust"]
        cols = ["token", "cluster", "value", "share_pct"]
        pie_src = df.loc[df["value"] >= limit, cols].copy()
        small = df.loc[df["value"] < limit]
        if not small.empty:
            pie_src = pd.concat(
                [
                    pie_src,
                    pd.DataFrame(
                        [
                            {
                                "token": f"прочее ({len(small)})",
                                "cluster": "прочее",
                                "value": float(small["value"].sum()),
                                "share_pct": float(small["share_pct"].sum()),
                            }
                        ]
                    ),
                ],
                ignore_index=True,
            )
        pie = (
            alt.Chart(pie_src)
            .mark_arc(innerRadius=48, outerRadius=148)
            .encode(
                theta=alt.Theta("value:Q"),
                color=alt.Color(
                    "token:N",
                    legend=alt.Legend(title=None, orient="bottom", columns=3),
                ),
                tooltip=[
                    alt.Tooltip("token:N", title="Токен"),
                    alt.Tooltip("cluster:N", title="Кластер"),
                    alt.Tooltip("value:Q", title="Стоимость, $", format=",.2f"),
                    alt.Tooltip("share_pct:Q", title="Доля, %", format=".1f"),
                ],
            )
            .properties(height=430, title="Доли по токенам")
        )
        st.altair_chart(pie, width="stretch")

    d = dust(df, THRESHOLDS["dust_limit"])
    st.caption(f"Пыль: {len(d)} позиций на ${d['value'].sum():,.0f}.")


render_portfolio()

# ------------------------------------------------------------------ valuations (Valueverse)
def _vv_money(value: float | None) -> str:
    """Деньги в читаемом виде: миллиарды/миллионы/тысячи."""
    if value is None:
        return "—"
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= limit:
            return f"${value / limit:,.2f}{suffix}"
    return f"${value:,.0f}"


def _vv_multiple(value: float | None) -> str:
    return "—" if value is None else f"{value:,.2f}×"


def _vv_age() -> str:
    hours = valueverse_age_hours()
    if hours is None:
        return "нет снимка"
    if hours < 1:
        return f"{int(hours * 60)} мин назад"
    if hours < 48:
        return f"{hours:.0f} ч назад"
    return f"{hours / 24:.0f} дн назад"


@st.fragment
def render_valuations() -> None:
    """P/FCFt по Valueverse: скринер по всем токенам раздела и карточка токена."""
    data = valueverse_load()

    anchor("nav-valuations")
    head, b_refresh = st.columns([3, 1.4])
    head.subheader("Valuations — доход холдерам по Valueverse")
    if b_refresh.button(
        "Обновить из Valueverse", width="stretch",
        help="Перечитать все токены раздела из api.valueverse.ai и записать data/valuations.json",
    ):
        try:
            fresh = valueverse_snapshot()
            valueverse_save(fresh)
            st.rerun()
        except Exception as exc:
            st.error(f"Valueverse не ответил: {exc}")

    st.caption(
        "P/FCFt — во сколько раз база капитала больше годового потока холдерам: "
        "низкое число значит, что за токен платят меньше относительно того, что он "
        "приносит держателю. Поток — не дивиденд всем: это либо грубое "
        "финансирование, либо косвенный захват стоимости (комиссии, байбэки, "
        "выкуп). У каждой строки подписан сценарий — какая именно часть потока "
        "считается. Источник: api.valueverse.ai, снимок свой (кнопка справа) — "
        "обновляется командой `python scripts/refresh_valuations.py`."
    )

    rows = data.get("rows") or []
    if not rows:
        st.info(
            "Снимка Valueverse нет. Локально: `python scripts/refresh_valuations.py` "
            "(нужен VALUEVERSE_API_KEY в .env)."
        )
        return

    st.caption(
        f"Данные Valueverse на {_msk_stamp(data.get('as_of'))} · снимок снят "
        f"{_vv_age()} · токенов {len(rows)}, с расчётом {sum(1 for r in rows if r.get('status') == 'ok')}."
    )
    if (valueverse_age_hours() or 0) > 30:
        st.info(
            "Снимок старше суток — числа P/FCFt меняются ежедневно. "
            "Нажми «Обновить из Valueverse» или запусти `python scripts/refresh_valuations.py`."
        )
    for err in data.get("errors") or []:
        st.warning(err)

    # --- скринер ---------------------------------------------------------
    st.markdown("**Скринер: P/FCFt по окнам**")
    ctrl1, ctrl2 = st.columns([1.2, 2])
    order_window = ctrl1.selectbox(
        "Ранжировать по окну",
        options=list(WINDOW_LABELS),
        index=list(WINDOW_LABELS).index(data.get("window", "30d"))
        if data.get("window", "30d") in WINDOW_LABELS
        else 1,
        format_func=lambda w: WINDOW_LABELS[w],
        help="Место считается среди токенов ранкинга Valueverse: от низкого P/FCFt к высокому.",
    )
    held = {str(p["token"]).upper() for p in PORTFOLIO}
    only_mine = ctrl2.checkbox(
        f"Только мои токены ({len(held & {str(r.get('symbol', '')).upper() for r in rows})} из портфеля на радаре)"
    )

    def window_of(row: dict, window: str) -> float | None:
        return ((row.get("windows") or {}).get(window) or {}).get("p_fcf")

    shown = [r for r in rows if not only_mine or str(r.get("symbol", "")).upper() in held]
    shown.sort(
        key=lambda r: (
            window_of(r, order_window) is None,
            window_of(r, order_window) if window_of(r, order_window) is not None else 0.0,
        )
    )

    table = pd.DataFrame(
        [
            {
                "#": str(r["rank"]) if r.get("rank") else "—",
                "Токен": r.get("symbol"),
                "Название": r.get("name"),
                "Сценарий": r.get("scenario_label") or "нет расчёта",
                **{WINDOW_LABELS[w]: _vv_multiple(window_of(r, w)) for w in WINDOW_LABELS},
                "База капитала": _vv_money(r.get("base")),
                f"Поток {WINDOW_LABELS[order_window]}": _vv_money(
                    ((r.get("windows") or {}).get(order_window) or {}).get("flow")
                ),
                "Годовой поток": _vv_money(
                    ((r.get("windows") or {}).get(order_window) or {}).get("annualized")
                ),
                "В портфеле": "да" if str(r.get("symbol", "")).upper() in held else "",
            }
            for r in shown
        ]
    )
    st.dataframe(table, hide_index=True, width="stretch", height=560)
    st.caption(
        "Прочерк — расчёта в этом окне нет: у токенов из списка roadmap "
        "(BNKR, COW, DIEM, GNO, SYRUP, VVV, WALLET, WELL) поток холдерам не "
        "публикуется, у AAVE / CHIP / CLANKER расходятся окна наблюдения, "
        "у VELO токен устарел и из ранкинга выведен."
    )

    # --- карточка токена ------------------------------------------------
    st.divider()
    st.markdown("**Карточка токена**")
    options = [r for r in rows if r.get("status") == "ok"]
    if not options:
        st.info("В снимке нет токенов с расчётом.")
        return

    pick = st.selectbox(
        "Токен",
        options=[r["slug"] for r in options],
        format_func=lambda slug: next(
            (f"{r.get('symbol')} — {r.get('name')}" for r in options if r["slug"] == slug), slug
        ),
        index=next(
            (i for i, r in enumerate(options) if str(r.get("symbol", "")).upper() == "CRV"), 0
        ),
    )
    row = next(r for r in options if r["slug"] == pick)
    windows = row.get("windows") or {}
    base = row.get("base")

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Цена", _vv_money(row.get("price")) if (row.get("price") or 0) >= 1 else (
        f"${row['price']:,.6f}" if row.get("price") else "—"
    ))
    m2.metric("База капитала", _vv_money(base))
    m3.metric("P/FCFt, 30 дн", _vv_multiple(window_of(row, "30d")))
    m4.metric("Годовой поток (30 дн)", _vv_money((windows.get("30d") or {}).get("annualized")))
    m5.metric(
        "Место в ранкинге",
        f"{row['rank']} из {sum(1 for r in rows if r.get('rank'))}" if row.get("rank") else "вне ранкинга",
        help="Место по 30-дневному P/FCFt среди токенов ранкинга Valueverse.",
    )

    st.caption(
        "Сценарий: "
        + " · ".join(
            part
            for part in (
                f"**{row.get('scenario_label')}**" if row.get("scenario_label") else "",
                row.get("scenario_note") or "",
                row.get("capital_label") or "",
            )
            if part
        )
    )
    if row.get("scenario_description"):
        st.caption(row["scenario_description"])
    if row.get("url"):
        st.caption(f"Первоисточник: [{row['url']}]({row['url']})")

    card = pd.DataFrame(
        [
            {
                "Окно": WINDOW_LABELS[w],
                "P/FCFt": _vv_multiple((windows.get(w) or {}).get("p_fcf")),
                "Поток за окно": _vv_money((windows.get(w) or {}).get("flow")),
                "Годовой поток": _vv_money((windows.get(w) or {}).get("annualized")),
                "База капитала": _vv_money(base),
                "Наблюдение": (windows.get(w) or {}).get("date") or "—",
            }
            for w in WINDOW_LABELS
        ]
    )
    left, right = st.columns([3, 2])
    with left:
        st.dataframe(card, hide_index=True, width="stretch")
        st.caption(
            "P/FCFt = база капитала ÷ годовой поток. Годовой поток = поток за окно × "
            f"365 ÷ дней окна (`365/{WINDOW_DAYS['30d']}` для месяца). Проверено: наши "
            "пересчёты сходятся с числом Valueverse до второго знака."
        )
    with right:
        bar_df = pd.DataFrame(
            [
                {
                    "Окно": WINDOW_LABELS[w],
                    "P/FCFt": (windows.get(w) or {}).get("p_fcf"),
                }
                for w in WINDOW_LABELS
                if (windows.get(w) or {}).get("p_fcf") is not None
            ]
        )
        if not bar_df.empty:
            bar = (
                alt.Chart(bar_df)
                .mark_bar()
                .encode(
                    x=alt.X("P/FCFt:Q", title="во сколько раз капитал больше потока"),
                    y=alt.Y("Окно:N", sort=list(WINDOW_LABELS.values()), title=None),
                    color=alt.Color("P/FCFt:Q", scale=alt.Scale(scheme="teals"), legend=None),
                    tooltip=[
                        alt.Tooltip("Окно:N"),
                        alt.Tooltip("P/FCFt:Q", format=",.2f"),
                    ],
                )
                .properties(height=260, title="P/FCFt по окнам")
            )
            st.altair_chart(bar, width="stretch")


render_valuations()

# ------------------------------------------------------------------ отчёт за месяц
anchor("nav-report")
st.subheader("Отчёт за месяц")
st.caption(
    "Доходность месяца = (стоимость в конце − стоимость в начале − взносы за месяц) / "
    "стоимость в начале. Взносы вычитаются, иначе любая докупка выглядела бы ростом."
)

hist = load_history()
months = monthly_report(hist)
summ = summary(hist, months)

rp1, rp2, rp3, rp4 = st.columns(4)
rp1.metric("Портфель (рыночная)", money_usd(summ["total"]),
           f"с {summ.get('start_date', '—')}", delta_color="off")
if summ.get("net") is not None:
    # Подпись обязана отличаться от живой цифры в «Моих целях»: здесь число берётся
    # из последнего снимка истории, а доли в дни без замера расходятся на десятки
    # долларов. Одинаковый ярлык на разные числа — это и есть «две правды» в дашборде.
    rp2.metric(
        "Собственный капитал (снимок)",
        money_usd(summ["net"]),
        f"минус долг {money_usd(summ['net_debt'])}",
        delta_color="off",
    )
else:
    rp2.metric("Собственный капитал (снимок)", "—", "в истории долга нет", delta_color="off")
if months:
    cur = next((m for m in reversed(months) if m["points"] >= 2), months[-1])
    rp3.metric(
        f"{cur['month']} — доходность",
        f"{cur['return_pct']:+.2f}%",
        f"рост ${cur['growth_usd']:+,.0f}",
    )
rp4.metric(
    "С начала учёта",
    f"{summ['cum_return_pct']:+.2f}%",
    f"взносы ${summ['deposits']:,.0f}",
    delta_color="off",
)

if months:
    report_table = pd.DataFrame(
        [
            {
                "Месяц": m["month"],
                "Начало": f"${m['start']:,.0f}",
                "Конец": f"${m['end']:,.0f}",
                "Взносы": f"${m['deposits']:,.0f}",
                "Правка базы": f"${m['adjustment']:,.0f}" if m.get("adjustment") else "—",
                "Рост": f"${m['growth_usd']:+,.0f}",
                "Доходность": f"{m['return_pct']:+.2f}%",
                "Точек": m["points"],
            }
            for m in months
        ]
    )
    st.dataframe(report_table, hide_index=True, width="stretch")
    if any(m.get("adjustment") for m in months):
        st.caption(
            "«Правка базы» — разовая корректировка, а не результат рынка: в декабре "
            "учёт переведён на он-чейн (Zerion), поэтому впервые появились wstETH, "
            "залоченный veAERO, LP-позиции и вторая заёмная позиция. Из доходности "
            "эта сумма вычтена, иначе месяц показал бы фальшивый рост."
        )
else:
    st.info("Пока нет снимков — нажми «Снять снимок сейчас», чтобы начать историю.")

# --- прирост количества и средней цены за отчётный месяц -------------------
st.markdown("**Прирост количества и средней цены (BTC / ETH)**")
st.caption(
    "Что делали руки за отчётный месяц: сколько токена докуплено, какая это доля "
    "запаса и как докупки сдвинули среднюю цену входа. Операции берутся из журнала."
)

if months:
    period_start = f"{months[-1]['month']}-01"
    try:
        df_grow, _, _, _ = cached_portfolio()
        flows_now = load_flows()
        grow_rows = asset_growth(
            df_grow, flows_now, period_start, COST_BASIS, tokens=("BTC", "ETH")
        )
        other_rows = [
            r
            for r in asset_growth(df_grow, flows_now, period_start, COST_BASIS)
            if r["token"] not in ("BTC", "ETH") and abs(r["qty_added"]) > 1e-12
        ]
    except Exception as exc:
        st.error(f"Прирост не посчитался: {exc}")
        grow_rows, other_rows = [], []

    if grow_rows:
        def money_or_dash(value, digits=2):
            return f"${value:,.{digits}f}" if value is not None else "—"

        grow_table = pd.DataFrame(
            [
                {
                    "Токен": r["token"],
                    "Кол-во было": fmt_qty(r["qty_start"]),
                    "Кол-во стало": fmt_qty(r["qty_now"]),
                    "Прирост, шт": f"{r['qty_added']:+,.6f}".rstrip("0").rstrip("."),
                    "Прирост, %": (
                        f"{r['added_pct_of_start']:+.1f}%" if r["added_pct_of_start"] is not None else "—"
                    ),
                    "Доля прироста в запасе": (
                        f"{r['added_pct_of_now']:+.1f}%" if r["added_pct_of_now"] is not None else "—"
                    ),
                    "Средняя цена была": money_or_dash(r["avg_start"]),
                    "Средняя цена стала": money_or_dash(r["avg_now"]),
                    "Δ средней": (
                        f"${r['avg_delta']:+,.2f}" if r["avg_delta"] is not None else "—"
                    ),
                    "Δ средней, %": (
                        f"{r['avg_delta_pct']:+.1f}%" if r["avg_delta_pct"] is not None else "—"
                    ),
                    "Куплено по средней": money_or_dash(r["buy_avg"]),
                }
                for r in grow_rows
            ]
        )
        st.dataframe(grow_table, hide_index=True, width="stretch")

        other = other_rows
        if other:
            ops_text = ", ".join(
                f"{r['token']} {r['qty_added']:+,.4f}".rstrip("0").rstrip(".") for r in other
            )
            st.caption(f"Другие операции периода: {ops_text}.")

        st.caption(
            f"Период: с {period_start}. «Прирост, %» — на сколько выросло количество "
            "относительно объёма на начало периода; «Доля прироста в запасе» — какая "
            "часть текущего запаса куплена за этот период. «Δ средней» — сдвиг средней "
            "цены входа: минус означает, что докупки шли ниже прежней средней."
        )
    else:
        st.info("За период операций не было.")
else:
    st.info("Отчёт появится после второго снимка истории.")

if st.button("Снять снимок сейчас"):
    snap = cached_portfolio()
    # Долг пишем в снимок: со 27.12.2026 оба числа («рыночная» и «собственный капитал»)
    # фиксируются на дату, и разрыв между ними не приходится достраивать в голове.
    _snap_debt = sum(float(r.get("usd") or 0) for r in (zerion_load().get("loans") or []))
    add_snapshot(
        datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%d"),
        float(snap[1]),
        deposits=0.0,
        note="снимок из дашборда",
        debt=_snap_debt,
    )
    st.rerun()

st.caption(
    "Снимки копятся в data/history.json. Первый отчёт частичный — история с 23.11. "
    "Снимки до 27.12.2026 записаны только рыночной стоимостью: долг в них не фиксировался, "
    "и задним числом он не достраивается — иначе график показал бы обвал там, где просто "
    "сменился способ учёта. Собственный капитал появляется в снимках с 27.12.2026."
)

# ------------------------------------------------------------------ бенчмарк
anchor("nav-bench")
st.subheader("Бенчмарк: портфель против простого холда")
st.caption(
    "Те же деньги в дату первого снимка: что было бы, если держать BTC, 50/50 BTC+ETH "
    "или сидеть в стейблах. Все ряды нормированы к 100 на старте."
)

bench_apr = st.slider(
    "Ставка по стейблам, % годовых", min_value=0.0, max_value=20.0,
    value=0.0, step=0.5, key="bench_apr",
)


@st.cache_data(ttl=21600, show_spinner=False)
def cached_closes(start_iso: str, end_iso: str) -> dict:
    return daily_closes((1, 1027), start_iso, end_iso)


BENCH_NAMES = {
    "portfolio": "Портфель",
    "btc": "Холд BTC",
    "mix": "50/50 BTC+ETH",
    "stables": "Холд стейблов",
}

if len(hist) >= 2:
    try:
        now_iso = datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%dT%H:%M:%SZ")
        closes = cached_closes(f"{hist[0]['date']}T00:00:00Z", now_iso)
        bench = build_series(hist, closes, bench_apr)
    except Exception as exc:
        st.error(f"Бенчмарк не посчитался: {exc}")
        bench = []

    if bench:
        long_df = pd.DataFrame(bench)[["date", "portfolio", "btc", "mix", "stables"]]
        long_df = long_df.melt("date", var_name="series", value_name="value")
        long_df["series"] = long_df["series"].map(BENCH_NAMES)

        chart = (
            alt.Chart(long_df)
            .mark_line(point=True)
            .encode(
                x=alt.X("date:N", title=None),
                y=alt.Y("value:Q", title="Старт = 100", scale=alt.Scale(zero=False)),
                color=alt.Color("series:N", title=None, legend=alt.Legend(orient="bottom", columns=2)),
                tooltip=[
                    alt.Tooltip("date:N", title="Дата"),
                    alt.Tooltip("series:N", title="Ряд"),
                    alt.Tooltip("value:Q", title="Индекс", format=".1f"),
                ],
            )
            .properties(height=340)
        )
        st.altair_chart(chart, width="stretch")

        base_total = float(hist[0]["total"])
        last = bench[-1]
        rows = []
        for key, label in BENCH_NAMES.items():
            value_usd = last[f"{key}_usd"]
            rows.append(
                {
                    "Бенчмарк": label,
                    "Сейчас": f"${value_usd:,.0f}",
                    "За период": f"{(value_usd / base_total - 1) * 100:+.2f}%",
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

        diff = (last["portfolio_usd"] - last["mix_usd"]) / base_total * 100
        st.caption(
            f"Портфель против 50/50 BTC+ETH: {diff:+.2f} п.п. за период "
            f"({last['days']} дн.). Стейблы посчитаны по {bench_apr:.1f}% годовых."
        )
else:
    st.info(f"Нужно минимум два снимка истории — сейчас {len(hist)}.")

# ------------------------------------------------------------------ вклад по активам
anchor("nav-attrib")
st.subheader("Вклад по активам")
st.caption(
    "Кто дал плюс, а кто минус за период с первого снимка. Взносы вычтены: "
    "покупка не считается ростом."
)


@st.cache_data(ttl=21600, show_spinner=False)
def cached_closes_ids(ids: tuple[int, ...], start_iso: str, end_iso: str) -> dict:
    return daily_closes(ids, start_iso, end_iso)


if len(hist) >= 2:
    start_day = hist[0]["date"]
    base_total = float(hist[0]["total"])
    attr_rows: list[dict] = []
    attr_sum: dict = {}
    try:
        df_attr, _, _, _ = cached_portfolio()
        now_iso = datetime.now(timezone(timedelta(hours=3))).strftime("%Y-%m-%dT%H:%M:%SZ")
        closes_all = cached_closes_ids(
            tuple(int(x) for x in df_attr["cmc_id"].tolist()),
            f"{start_day}T00:00:00Z",
            now_iso,
        )
        attr_rows = attribute(df_attr, load_flows(), start_day, closes_all, base_total)
        attr_sum = attr_totals(attr_rows)
    except Exception as exc:
        st.error(f"Вклад не посчитался: {exc}")

    if attr_rows and attr_sum:
        a1, a2, a3 = st.columns(3)
        a1.metric("Было", f"${attr_sum['value_start']:,.0f}", start_day, delta_color="off")
        a2.metric("Стало", f"${attr_sum['value_now']:,.0f}", f"взносы ${attr_sum['deposit']:,.0f}", delta_color="off")
        a3.metric("Результат рынка", f"${attr_sum['contrib']:+,.0f}",
                  f"{(attr_sum['contrib'] / base_total * 100):+.2f}% к старту")

        table = pd.DataFrame(
            [
                {
                    "Токен": r["token"],
                    "Было": f"${r['value_start']:,.0f}",
                    "Стало": f"${r['value_now']:,.0f}",
                    "Взнос": f"${r['deposit']:,.0f}" if r["deposit"] else "—",
                    "Вклад": f"${r['contrib']:+,.0f}",
                    "Вклад, %": f"{(r['contrib'] / base_total * 100):+.2f}",
                }
                for r in attr_rows
            ]
        )
        st.dataframe(table, hide_index=True, width="stretch", height=420)

        bar_df = pd.DataFrame(
            [{"Токен": r["token"], "Вклад": r["contrib"]} for r in attr_rows]
        )
        bar = (
            alt.Chart(bar_df)
            .mark_bar()
            .encode(
                x=alt.X("Вклад:Q", title="$ за период"),
                y=alt.Y("Токен:N", sort="-x", title=None),
                color=alt.Color(
                    "Вклад:Q",
                    scale=alt.Scale(scheme="redblue", domainMid=0),
                    legend=None,
                ),
                tooltip=[alt.Tooltip("Токен:N"), alt.Tooltip("Вклад:Q", format=",.0f")],
            )
            .properties(height=400)
        )
        st.altair_chart(bar, width="stretch")
        st.caption(
            "Положительный вклад — актив принёс больше, чем стоил в начале периода. "
            "Отрицательный — просел. Сумма вкладов равна результату рынка за период."
        )
else:
    st.info(f"Нужно минимум два снимка истории — сейчас {len(hist)}.")

# ------------------------------------------------------------------ мои цели
anchor("nav-trip")
st.subheader("Мои цели")
st.caption(
    "Целей две, и они в разных единицах. Отпуск — рублёвая копилка на отдельном счёте: "
    "крипта сюда не заходит, прогресс задают взносы. Портфель — доллары: прогресс считает "
    "рынок, и стоимость берётся ровно та же, что в разделе «Портфель»."
)


def rub(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ") + " ₽"


# --- цель 1: отпуск (рубли) --------------------------------------------------
st.markdown("#### Отпуск")
st.caption(
    "Купоны и проценты по вкладу по месяцам не разношу — на дату цели они влияют "
    "в пределах нескольких дней."
)

sav = load_savings()
prog = savings_progress(sav)

st.progress(
    min(prog["share"] / 100, 1.0),
    text=f"{rub(prog['saved'])} из {rub(prog['goal'])} — {prog['share']:.1f}%",
)

t1, t2, t3, t4 = st.columns(4)
t1.metric("Накоплено", rub(prog["saved"]))
t2.metric("Осталось", rub(prog["remaining"]))
t3.metric("Взнос в месяц", rub(prog["monthly"]))
if prog["months"] is not None:
    t4.metric(
        "Цель закроется",
        prog["eta"].strftime("%m.%Y") if prog["eta"] else "—",
        f"через {prog['months']:.1f} мес",
        delta_color="off",
    )

acc = pd.DataFrame(
    [
        {"Счёт": a.get("name"), "Сумма": rub(float(a.get("amount", 0))),
         "Комментарий": a.get("note", "")}
        for a in sav.get("accounts", [])
    ]
)
if not acc.empty:
    st.dataframe(acc, hide_index=True, width="stretch")

hist_rows = prog["history"]
if len(hist_rows) >= 2:
    hist_df = pd.DataFrame(
        [
            {"Дата": r["date"], "Баланс": rub(float(r.get("total", 0))),
             "Взнос": rub(float(r.get("contribution", 0)))}
            for r in hist_rows
        ]
    )
    st.dataframe(hist_df, hide_index=True, width="stretch")
else:
    st.caption("История только начата — движение будет видно после следующих взносов.")

# --- цель 2: портфель (доллары) ----------------------------------------------
st.markdown("#### Портфель")
goal_state = None
goal_err = None
_goal_stamp = None
_goal_total = 0.0   # рыночная стоимость; 0 — если портфель не прочитался
_goal_debt = 0.0    # долг по всем займам
try:
    _goal_raw, _goal_total, _goal_stamp, goal_err = cached_portfolio()
    _goal_df, _goal_total = allocations(_goal_raw)
    # Цель считаем от СОБСТВЕННОГО капитала: рыночная стоимость минус весь долг по займам.
    # Долг — не «строка рядом»: его гасят живыми деньгами. Считать цель от брутто значит
    # показывать пройденный путь на треть больше, чем он есть (26.12.2026: $5 843 против $4 275).
    _goal_debt = sum(float(r.get("usd") or 0) for r in (zerion_load().get("loans") or []))
    _goal_net = max(_goal_total - _goal_debt, 0.0)
    goal_state = portfolio_progress(_goal_net)
except Exception as exc:  # noqa: BLE001 — цель не должна ронять страницу
    goal_err = f"{type(exc).__name__}: {exc}"

if goal_state:
    st.progress(
        min(goal_state["share"] / 100, 1.0),
        text=f"{money_usd(goal_state['current'])} из {money_usd(goal_state['goal'])} — "
             f"{goal_state['share']:.1f}%",
    )
    g1, g2, g3 = st.columns(3)
    g1.metric("Собственный капитал", money_usd(goal_state["current"]))
    g2.metric("Осталось до цели", money_usd(goal_state["remaining"]))
    g3.metric("Пройдено", f"{goal_state['share']:.1f}%")
    if goal_state["reached"]:
        st.success(
            f"Цель {money_usd(goal_state['goal'])} достигнута — пора поднимать планку."
        )
    st.caption(
        f"Цель — {money_usd(goal_state['goal'])}; считается от собственного капитала: "
        f"рыночная стоимость {money_usd(_goal_total)} минус долг по займам {money_usd(_goal_debt)}. "
        f"Цены CMC, данные на {_msk_stamp(_goal_stamp)}."
    )
    _eta = eta_line(goal_state["current"])
    if _eta:
        st.markdown(_eta)
        st.caption(
            "Первая дата — жёсткая: она не зависит ни от рынка, ни от доходности позиций, "
            "только от взносов (взнос задан в `PORTFOLIO_MONTHLY`). Вторая — сценарий, "
            "а не обещание: доходность рынка не прогнозируется. Доход считается на весь "
            "портфель, включая новые взносы — если они будут лежать стейблами, "
            "работает первая дата."
        )
else:
    st.warning(f"Стоимость портфеля сейчас не прочитать: {goal_err}")

# --- резерв (стейблы) ---------------------------------------------------------
st.markdown("#### Резерв (стейблы)")
res_err = None
res_data = None
try:
    _bal_snap = zerion_load()
    _res = stable_reserve(_bal_snap)
    _equity = goal_state["current"] if goal_state else None
    res_data = {"res": _res,
                "st": reserve_status(_res["total_usd"], _equity, RESERVE_NORM),
                "stamp": _bal_snap.get("updated_at")}
except Exception as exc:  # noqa: BLE001 — резерв не должен ронять страницу
    res_err = f"{type(exc).__name__}: {exc}"

if res_data:
    _res, _st = res_data["res"], res_data["st"]
    if _st["share_pct"] is None:
        st.metric("Резерв", money_usd(_res["total_usd"]))
        st.caption("Собственный капитал не прочитан — долю и норму не считаю.")
    else:
        st.progress(
            min(_st["share_pct"] / _st["high"], 1.0),
            text=f"{money_usd(_res['total_usd'])} — {_st['share_pct']:.1f}% от собственного "
                 f"капитала (норма {_st['low']:.0f}–{_st['high']:.0f}%)",
        )
        r1, r2, r3 = st.columns(3)
        r1.metric("Резерв", money_usd(_res["total_usd"]))
        r2.metric("Из него в протоколах", money_usd(_res["protocol_usd"]),
                  "вывод ослабит HF", delta_color="off")
        r3.metric("До нижней нормы", money_usd(_st["shortfall_usd"])
                  if _st["shortfall_usd"] else "набрана")
    _shown = [i for i in _res["items"] if i["usd"] >= 1.0]
    if _shown:
        _rows = [
            {"Где": f"{i['protocol']} · {i['chain']}", "Монета": i["symbol"],
             "Количество": f"{i['qty']:,.4f}", "Стоимость": money_usd(i["usd"])}
            for i in sorted(_shown, key=lambda x: -x["usd"])
        ]
        st.dataframe(pd.DataFrame(_rows), hide_index=True, width="stretch")
    _dust = _res["total_usd"] - sum(i["usd"] for i in _shown)
    _pool = sum(i["usd"] for i in _res["other_items"] if "aero" in i["protocol"].lower())
    st.caption(
        f"Резерв — свободные стейблы и поставленные в лендинг (Aave, HyperLend): их "
        f"возвращают выводом. Не в резерве {money_usd(_res['other_usd'])} стейблов: "
        f"капитал пула Aerodrome {money_usd(_pool)} (он уже учтён фарм-позицией), "
        f"рынки предсказаний и незабранные награды. Стейбл-долг здесь не вычитается: "
        f"он уже вычтен в собственном капитале, второй раз его считать нельзя. "
        f"Мелочь меньше доллара — ${_dust:.2f}: в резерве учтена, в таблице не показана. "
        f"Данные с цепи на {_msk_stamp(res_data['stamp'])}."
    )
else:
    st.warning(f"Резерв сейчас не прочитать: {res_err}")

st.divider()
st.caption(
    f"Версия {APP_VERSION}. Нативные балансы — RPC (Arbitrum, Ethereum, Base, "
    "Robinhood Chain, HyperEVM); HF и залог — Aave v3; перпы — Hyperliquid API."
)