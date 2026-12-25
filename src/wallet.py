"""Чтение кошелька и позиции Aave напрямую через JSON-RPC.

Без web3: только eth_call и ручная упаковка calldata. Так меньше зависимостей
и понятно, что именно отправляется в сеть.
"""

from __future__ import annotations

import re
import time
from decimal import Decimal

import requests

# Публичные RPC, по несколько на сеть: если первый не ответил, пробуем следующий.
# Свои платные (Alchemy/QuickNode) лучше держать первыми — они стабильнее.
RPC: dict[str, list[str]] = {
    "arbitrum": [
        "https://arb1.arbitrum.io/rpc",
        "https://arbitrum-one-rpc.publicnode.com",
        "https://arbitrum.drpc.org",
    ],
    "ethereum": [
        "https://ethereum-rpc.publicnode.com",
        "https://eth.drpc.org",
    ],
    "base": [
        "https://mainnet.base.org",
        "https://base.drpc.org",
    ],
    "robinhood": [
        "https://rpc.mainnet.chain.robinhood.com",
    ],
    "hyperliquid": [
        "https://rpc.hyperliquid.xyz/evm",
    ],
}

# Aave v3 Pool (одинаковый адрес в Arbitrum и Base — проверять при смене сети).
AAVE_V3_POOL: dict[str, str] = {
    "arbitrum": "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
    "base": "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5",
}

# Селекторы функций
_SEL_BALANCE_OF = "0x70a08231"          # balanceOf(address)
_SEL_ACCOUNT_DATA = "0xbf92857c"        # getUserAccountData(address)

# Сколько секунд блок может отставать от наших часов, чтобы узлу можно было верить.
# Отставший узел отдаёт состояние прошлого, и оно попадает в историю как замер за
# сегодня: так однажды накопленные комиссии CL-позиции приехали вдвое меньше
# настоящих, и это чуть не ушло в суточный замер. Проверка стоит на уровне
# `_rpc`, то есть на всех чтениях цепи разом. 180 с — с запасом: Ethereum даёт
# блок за 12 с, Base за 2 с, а лишний запрос делается раз в минуту на узел.
MAX_BLOCK_AGE_S = 180
# Кэш проверки: за один замер делаются десятки вызовов, дёргать узел каждый раз
# незачем. Минуты хватает — за неё отставание не появится.
_FRESH_TTL_S = 60
_fresh_cache: dict[str, tuple[float, bool, str]] = {}

_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def is_address(value: str) -> bool:
    return bool(_ADDRESS_RE.match((value or "").strip()))


def _post(url: str, method: str, params: list, timeout: int) -> object:
    resp = requests.post(
        url,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    if "error" in payload:
        raise RuntimeError(payload["error"].get("message", "RPC error"))
    return payload["result"]


def node_tip_age(url: str, timeout: int = 10) -> float:
    """Насколько последний блок узла отстаёт от наших часов, в секундах.

    Отставание больше нуля всегда: блок появляется раньше, чем мы о нём спросим.
    Поэтому сравнивать надо не с нулём, а с `MAX_BLOCK_AGE_S`.
    """
    head = _post(url, "eth_getBlockByNumber", ["latest", False], timeout)
    if not isinstance(head, dict) or "timestamp" not in head:
        raise RuntimeError("узел не отдал заголовок блока")
    return time.time() - int(head["timestamp"], 16)


def node_is_fresh(url: str, timeout: int = 10) -> tuple[bool, str]:
    """Можно ли верить узлу. Возвращает (верить, пояснение для человека).

    Не верим только при **доказанном** отставании. Если заголовок блока не
    спросить (узел не поддерживает метод, таймаут, лимит запросов) — это не
    доказательство старости состояния, и блокировать чтение нельзя: иначе цепочка
    вроде Hyperliquid EVM, у которой запрос заголовка иногда отваливается, теряет
    данные целиком. Отдельно: узел, который молчит, провалит и сам вызов.
    """
    now = time.time()
    cached = _fresh_cache.get(url)
    if cached and now - cached[0] < _FRESH_TTL_S:
        return cached[1], cached[2]
    try:
        age = node_tip_age(url, timeout)
        fresh = age <= MAX_BLOCK_AGE_S
        note = "" if fresh else f"последний блок отстал на {age / 60:.0f} мин"
    except Exception as exc:
        fresh, note = True, f"свежесть не проверить ({type(exc).__name__})"
    _fresh_cache[url] = (now, fresh, note)
    return fresh, note


def _rpc(urls, method: str, params: list, timeout: int = 10) -> str:
    """Пробует RPC по очереди, пока один не ответит свежими данными.

    Узел, отставший больше `MAX_BLOCK_AGE_S`, пропускаем: его ответ — состояние
    прошлого, и для суточного замера это хуже, чем отсутствие ответа, потому что
    тихо превращается в «измерение за сегодня».
    """
    if isinstance(urls, str):
        urls = [urls]
    last_error: Exception | None = None
    for url in urls:
        fresh, note = node_is_fresh(url, timeout)
        if not fresh:
            last_error = RuntimeError(f"{url.split('/')[2]}: {note}")
            continue
        try:
            return _post(url, method, params, timeout)  # type: ignore[return-value]
        except Exception as exc:  # таймаут, 429, 5xx — идём к следующему RPC
            last_error = exc
            continue
    raise RuntimeError(f"Все RPC недоступны: {last_error}")


def _pad_address(address: str) -> str:
    return address.lower().replace("0x", "").rjust(64, "0")


def native_balance(address: str, chain: str = "arbitrum") -> Decimal:
    """Баланс нативного токена (ETH) в единицах токена."""
    if not is_address(address):
        raise ValueError("Некорректный адрес кошелька")
    result = _rpc(RPC[chain], "eth_getBalance", [address, "latest"])
    return Decimal(int(result, 16)) / Decimal(10**18)


def erc20_balance(
    token: str, address: str, decimals: int, chain: str = "arbitrum"
) -> Decimal:
    """Баланс ERC-20 через balanceOf."""
    if not is_address(address) or not is_address(token):
        raise ValueError("Некорректный адрес кошелька или токена")
    data = _SEL_BALANCE_OF + _pad_address(address)
    result = _rpc(RPC[chain], "eth_call", [{"to": token, "data": data}, "latest"])
    return Decimal(int(result, 16)) / Decimal(10**decimals)


def aave_account(address: str, chain: str = "arbitrum") -> dict:
    """Данные аккаунта в Aave v3: залог, долг, порог ликвидации, health factor.

    Возвращает значения в человеческих единицах (USD, доля, HF).
    """
    if not is_address(address):
        raise ValueError("Некорректный адрес кошелька")
    pool = AAVE_V3_POOL[chain]
    data = _SEL_ACCOUNT_DATA + _pad_address(address)
    result = _rpc(RPC[chain], "eth_call", [{"to": pool, "data": data}, "latest"])

    raw = result.replace("0x", "")
    words = [int(raw[i : i + 64], 16) for i in range(0, 6 * 64, 64)]
    collateral, debt, available, lt_bps, ltv_bps, hf = words

    return {
        "collateral_usd": collateral / 1e8,
        "debt_usd": debt / 1e8,
        # сколько ещё пул разрешает занять по LTV (без учёта health factor)
        "available_usd": available / 1e8,
        "liquidation_threshold": lt_bps / 1e4,
        "ltv": ltv_bps / 1e4,
        "health_factor": hf / 1e18,
        "has_debt": debt > 0,
        "chain": chain,
    }