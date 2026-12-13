"""Настройки дашборда: тестовые данные портфеля и пороги риска.

Здесь живёт всё, что пользователь может менять руками:
состав портфеля (пока тестовый), параметры займа и пороги предупреждений.
"""

from __future__ import annotations

# Версия приложения: меняется при правках, чтобы Streamlit Cloud точно
# перезапустил процесс, а не только перечитал скрипт (иначе в sys.modules
# остаются старые модули из src/ и падает с TypeError).
APP_VERSION = "1.20.0"

# Портфель: количества из снимка CoinMarketCap + id монет в CMC.
# Цены подтягиваются по id (а не по тикеру) — тикеры в CMC не уникальны.
# value — стоимость на момент снимка, нужна только если цену получить не удалось.
PORTFOLIO: list[dict] = [
    {"token": "ETH",   "cluster": "Мейджоры",        "chain": "Ethereum",        "cmc_id": 1027,  "qty": 1.5737,      "value": 2283.15},
    {"token": "BTC",   "cluster": "Мейджоры",        "chain": "Ethereum",        "cmc_id": 1,     "qty": 0.0167692,   "value": 787.64},
    {"token": "AERO",  "cluster": "veTokenomics",    "chain": "Base",            "cmc_id": 29270, "qty": 905.0056,    "value": 383.19},
    {"token": "HYPE",  "cluster": "DeFi-инфра",      "chain": "Hyperliquid",     "cmc_id": 32196, "qty": 4.7675,      "value": 312.51},
    {"token": "CVX",   "cluster": "veTokenomics",    "chain": "Ethereum",        "cmc_id": 9903,  "qty": 241.38,      "value": 291.41},
    {"token": "CRV",   "cluster": "veTokenomics",    "chain": "Ethereum",        "cmc_id": 6538,  "qty": 1298.9983,   "value": 240.34},
    {"token": "JUP",   "cluster": "Solana DeFi",     "chain": "Solana",          "cmc_id": 29210, "qty": 621.0824,    "value": 153.78},
    {"token": "USDT",  "cluster": "Стейблкоины",     "chain": "Arbitrum",        "cmc_id": 825,   "qty": 34.1602,     "value": 100.05},
    {"token": "LDO",   "cluster": "Стейкинг",        "chain": "Ethereum",        "cmc_id": 8000,  "qty": 399.7976,    "value": 98.75},
    {"token": "PONS",  "cluster": "Robinhood Chain", "chain": "Robinhood Chain", "cmc_id": 40938, "qty": 1014.8225,   "value": 97.22},
    {"token": "INDEX", "cluster": "Robinhood Chain", "chain": "Robinhood Chain", "cmc_id": 40859, "qty": 19418.8862,  "value": 88.22},
    {"token": "ARB",   "cluster": "L2 / инфра",      "chain": "Arbitrum",        "cmc_id": 11841, "qty": 551.7749,    "value": 63.73},
    {"token": "STRK",  "cluster": "L2 / инфра",      "chain": "Starknet",        "cmc_id": 22691, "qty": 1845.4883,   "value": 59.72},
    {"token": "APT",   "cluster": "L2 / инфра",      "chain": "Aptos",           "cmc_id": 21794, "qty": 48.0427,     "value": 18.90},
    {"token": "ZK",    "cluster": "L2 / инфра",      "chain": "zkSync",          "cmc_id": 24091, "qty": 2676.7748,   "value": 18.89},
    {"token": "PYTH",  "cluster": "Solana DeFi",     "chain": "Solana",          "cmc_id": 28177, "qty": 254.5627,    "value": 13.39},
    {"token": "W",     "cluster": "L2 / инфра",      "chain": "Wormhole",        "cmc_id": 29587, "qty": 1301.9197,   "value": 11.19},
    {"token": "PEPE",  "cluster": "Мемы",            "chain": "Ethereum",        "cmc_id": 24478, "qty": 347022.5873, "value": 1.86},
    {"token": "DEGEN", "cluster": "Мемы",            "chain": "Base",            "cmc_id": 30096, "qty": 1129.4413,   "value": 0.81},
]

# Параметры позиции в Aave (Arbitrum). Значения по умолчанию — текущее состояние.
# Сама позиция (проверено чтением пула и Zerion 08.12.2026):
#   залог: wstETH 1,1126 + WETH 0,7620 + WBTC 0,0170 ≈ $3 852 (79% — ETH-часть)
#   долг:  USDC 1 713,99 ≈ $1 714; взвешенный LT 0,8102, HF 1,82
# Вторая, мелкая позиция — 0x6468…5696: залог $73 (ARB), долг $23 (USDC), LT 0,6507, HF 2,07.
# Третья — HyperLend на HyperEVM: залог kHYPE+WHYPE ≈ $416, долг USDT0 ≈ $133
# (подтягивается из data/balances.json, отдельного RPC-чтения нет).
AAVE_PARAMS: dict = {
    "protocol": "Aave v3",
    "chain": "Arbitrum",
    "collateral": ["wstETH", "WETH", "WBTC"],
    "debt_asset": "USDC",
    "hf": 1.82,
    "lt": 0.8102,
    # Ставка займа по USDC на Aave v3 Arbitrum: ~5,9% при высокой утилизации
    # (Risk Stewards 26.11.2026). Проверять по пулу при заметном движении ставок.
    "borrow_apy": 5.9,
    "farm_apy": 11.0,
}

# Себестоимость позиции ETH — из личного учёта, правится руками.
# История: крупный вход $1 500 по $2 700 (≈0,5556 ETH), остальное — докупки ниже.
# 08.12.2026: +0,273176 ETH за $388,34 (средняя $1 421,56) → средняя $2 267,61.
# Количество приведено к он-чейн (wstETH + WETH + ETH = 2,189 ETH-эквивалента):
# средняя Сергея считается на всю эфирную позицию, а не на «голый» ETH.
# BTC: средняя названа Сергеем (66 726) после декабрьских докупок по $46 729 —
# отсюда средняя на начало декабря выводится обратным счётом (~72 621).
COST_BASIS: dict[str, dict] = {
    "ETH": {"qty": 2.189, "avg": 2267.61},
    "BTC": {"qty": 0.018146, "avg": 66726.0},
}

# Сколько часов он-чейн срез (data/balances.json) считается свежим.
# Пока срез свежий — количества берутся с сети (Zerion, суточная задача),
# старше — остаются ручные значения из PORTFOLIO.
BALANCES_MAX_AGE_H = 36

# Протоколы, позиции которых не считаем активами портфеля.
# GMX — пул с плечом: стоимость депозита не равна чистому активу
# (внутри те же заёмные деньги), поэтому в нетто-позицию он не входит.
EXCLUDED_PROTOCOLS: tuple[str, ...] = ("gmx",)

# Ставка займа и доходность фарма: источники и запасные значения.
# Живые числа приходят из src/rates.py (пул Aave v3 и DeFiLlama), а значения
# ниже используются, только если сеть не ответила — тогда в интерфейсе рядом
# с полем горит метка «вручную». Ручные числа дублируют AAVE_PARAMS, чтобы
# старые вызовы не менялись.
RATES: dict = {
    "manual": {"borrow_apy": AAVE_PARAMS["borrow_apy"], "farm_apy": AAVE_PARAMS["farm_apy"]},
    "sources": {
        "aave_chain": "arbitrum",
        "aave_asset": "USDC",
        "farm_project": "fables",
        "farm_chain": "Robinhood Chain",
    },
    # Пара токенов фарма, если по кошельку её определить не удалось.
    "fallback_pair": ("ETH", "USDG"),
}

# Пороги, при которых дашборд ругается.
THRESHOLDS: dict = {
    "max_single_share": 40.0,   # доля одного актива, %
    "min_stable_share": 10.0,   # минимальная доля стейблов, %
    "dust_limit": 100.0,        # позиция «пыль», $
    "pie_dust": 10.0,           # на круговой диаграмме всё дешевле этого уходит в «прочее», $
    "min_net_carry": 5.0,       # чистый карри (фарм - займ), п.п.
    "hf_watch": 1.5,            # уровень, на котором принимаем решение
    "hf_action": 1.4,           # уровень, на котором действуем
}