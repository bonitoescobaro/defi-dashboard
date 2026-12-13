"""Тесты модуля ставок и доходности фарма.

Сеть в тестах не дёргается: RPC и DeFiLlama подменяются заглушками, чтобы
проверять логику, а не доступность внешнего сервиса.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.rates as rates_module  # noqa: E402
from src.config import RATES  # noqa: E402
from src.rates import (  # noqa: E402
    RAY,
    carry_value,
    fables_pairs_from_positions,
    flags_of,
    match_fables_pool,
    rate_fields,
    ray_to_pct,
    read_aave_borrow_apy,
    read_fables_farm_apy,
    resolve,
    words_from_hex,
)


def _payload(*, supply_ray: int = 0, borrow_ray: int = 0, words: int = 15) -> str:
    """Ответ getReserveData: конфигурация, индексы и ставки в ray."""
    slots = [0] * words
    slots[1] = 10**27          # liquidityIndex
    slots[2] = supply_ray      # currentLiquidityRate
    slots[3] = 10**27          # variableBorrowIndex
    slots[4] = borrow_ray      # currentVariableBorrowRate
    return "0x" + "".join(f"{slot:064x}" for slot in slots)


def _pool(symbol: str, *, apy: float, mean30: float | None, base=None, reward=295.0,
          chain: str = "Robinhood Chain", project: str = "fables", outlier: bool = True,
          pool_id: str = "ead44bac-2f4e-52ce-8990-9ff9ab787d7a") -> dict:
    return {
        "pool": pool_id,
        "project": project,
        "chain": chain,
        "symbol": symbol,
        "apy": apy,
        "apyBase": base,
        "apyReward": reward,
        "apyMean30d": mean30,
        "tvlUsd": 497155.0,
        "outlier": outlier,
    }


FABLES_ETH_USDG = _pool("ETH-USDG", apy=295.3656, mean30=224.76613)
OTHER_FABLES_POOL = _pool("USDG-CBBTC", apy=35.3671, mean30=59.54221, pool_id="c86f4801")

# Готовые словари для тестов интерфейсных полей.
LIVE_BORROW = {
    "apy_pct": 4.1474,
    "source": "Aave v3 Pool 0x79…: getReserveData(USDC)",
    "read_at": "2026-12-13T09:00:00+00:00",
}
FABLES_FARM = read_fables_farm_apy([("ETH", "USDG")], pools=[FABLES_ETH_USDG])


class RayConversionTest(unittest.TestCase):
    def test_ray_to_percent(self):
        self.assertAlmostEqual(ray_to_pct(RAY), 100.0, places=9)
        self.assertAlmostEqual(ray_to_pct(0), 0.0, places=9)
        self.assertAlmostEqual(ray_to_pct(41473903251408766555618873), 4.147390325, places=6)
        self.assertIsNone(ray_to_pct(None))

    def test_variable_borrow_rate_from_contract_read(self):
        borrow_ray = 41473903251408766555618873  # живое значение из пула 13.12.2026
        got = read_aave_borrow_apy(rpc_call=lambda urls, method, params: _payload(
            supply_ray=31649457205539042180899423, borrow_ray=borrow_ray))
        self.assertIsNotNone(got)
        self.assertAlmostEqual(got["apy_pct"], 4.1474, places=3)
        self.assertAlmostEqual(got["supply_apy_pct"], 3.1649, places=3)
        self.assertIn("getReserveData(USDC)", got["source"])
        self.assertTrue(got["read_at"])

    def test_one_ray_is_one_percent(self):
        got = read_aave_borrow_apy(rpc_call=lambda urls, method, params: _payload(borrow_ray=RAY))
        self.assertAlmostEqual(got["apy_pct"], 100.0, places=6)

    def test_unavailable_rpc_gives_none_not_zero(self):
        def boom(urls, method, params):
            raise RuntimeError("Все RPC недоступны: timeout")

        self.assertIsNone(read_aave_borrow_apy(rpc_call=boom))

    def test_malformed_answer_gives_none(self):
        self.assertIsNone(read_aave_borrow_apy(rpc_call=lambda urls, method, params: "0x1234"))
        self.assertIsNone(read_aave_borrow_apy(rpc_call=lambda urls, method, params: "не hex"))
        with self.assertRaises(ValueError):
            words_from_hex("0x1234")

    def test_unknown_asset_is_none(self):
        self.assertIsNone(read_aave_borrow_apy(asset="DAI", rpc_call=lambda *a: _payload()))


class FablesPairTest(unittest.TestCase):
    def test_pair_from_wallet_positions(self):
        rows = [
            {"symbol": "USDG", "protocol": "Fables", "kind": "deposit"},
            {"symbol": "ETH", "protocol": "Fables", "kind": "deposit"},
            {"symbol": "ETH", "protocol": "Fables", "kind": "reward"},
            {"symbol": "USDC", "protocol": "Aave V3", "kind": "loan"},
        ]
        self.assertEqual(fables_pairs_from_positions(rows), [("ETH", "USDG")])

    def test_single_token_has_no_pair(self):
        rows = [{"symbol": "USDG", "protocol": "Fables", "kind": "deposit"}]
        self.assertEqual(fables_pairs_from_positions(rows), [])

    def test_rewards_alone_do_not_make_a_pair(self):
        rows = [
            {"symbol": "ETH", "protocol": "Fables", "kind": "reward"},
            {"symbol": "USDG", "protocol": "Fables", "kind": "reward"},
        ]
        self.assertEqual(fables_pairs_from_positions(rows), [])

    def test_match_is_order_and_case_insensitive(self):
        got = match_fables_pool([FABLES_ETH_USDG, OTHER_FABLES_POOL], ("usdg", "eth"))
        self.assertIs(got, FABLES_ETH_USDG)

    def test_no_match_returns_none(self):
        self.assertIsNone(match_fables_pool([OTHER_FABLES_POOL], ("ETH", "USDG")))
        self.assertIsNone(match_fables_pool([], ("ETH", "USDG")))

    def test_ambiguous_pools_return_none(self):
        twin = _pool("USDG-ETH", apy=10.0, mean30=9.0, pool_id="twin")
        self.assertIsNone(match_fables_pool([FABLES_ETH_USDG, twin], ("ETH", "USDG")))

    def test_other_chain_does_not_match(self):
        elsewhere = _pool("ETH-USDG", apy=10.0, mean30=9.0, chain="Base")
        self.assertIsNone(match_fables_pool([elsewhere], ("ETH", "USDG")))

    def test_other_project_does_not_match(self):
        other = _pool("ETH-USDG", apy=10.0, mean30=9.0, project="uniswap-v3")
        self.assertIsNone(match_fables_pool([other], ("ETH", "USDG")))


class FablesApyTest(unittest.TestCase):
    def test_carry_uses_30d_mean_and_keeps_live_apart(self):
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[FABLES_ETH_USDG, OTHER_FABLES_POOL])
        self.assertIsNotNone(farm)
        self.assertEqual(carry_value(farm), 224.76613)
        self.assertAlmostEqual(farm["apy_live_pct"], 295.3656, places=4)
        self.assertEqual(farm["symbol"], "ETH-USDG")
        self.assertIn("DeFiLlama", farm["source"])
        self.assertTrue(farm["read_at"])

    def test_emission_and_outlier_flags(self):
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[FABLES_ETH_USDG])
        self.assertTrue(farm["emission_only"])
        self.assertTrue(farm["outlier"])
        self.assertEqual(flags_of(farm), ["эмиссия", "выброс"])

    def test_base_yield_pool_is_not_marked_emission_only(self):
        pooled = _pool("ETH-USDG", apy=6.0, mean30=5.5, base=4.0, reward=2.0, outlier=False)
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[pooled])
        self.assertFalse(farm["emission_only"])
        self.assertEqual(flags_of(farm), [])

    def test_missing_mean30d_is_none_for_carry(self):
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[_pool("ETH-USDG", apy=12.0, mean30=None)])
        self.assertIsNone(carry_value(farm))
        self.assertAlmostEqual(farm["apy_live_pct"], 12.0, places=6)

    def test_pool_absent_from_api_answer(self):
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[OTHER_FABLES_POOL])
        self.assertIsNone(farm)

    def test_first_matching_pair_wins(self):
        farm = read_fables_farm_apy(
            [("FOO", "BAR"), ("ETH", "USDG")], pools=[FABLES_ETH_USDG, OTHER_FABLES_POOL])
        self.assertEqual(farm["symbol"], "ETH-USDG")


class ResolveFallbackTest(unittest.TestCase):
    LIVE = {"apy_pct": 4.1474, "source": "Aave v3 Pool 0x79…: getReserveData(USDC)",
            "read_at": "2026-12-13T09:00:00+00:00"}

    def test_network_available_uses_live_value(self):
        picked = resolve(self.LIVE, 5.9)
        self.assertEqual(picked["label"], "сеть")
        self.assertAlmostEqual(picked["value"], 4.1474, places=4)
        self.assertIn("getReserveData", picked["detail"])
        self.assertEqual(picked["read_at"], self.LIVE["read_at"])
        self.assertEqual(picked["flags"], [])

    def test_network_down_falls_back_to_manual_with_label(self):
        picked = resolve(None, 5.9)
        self.assertEqual(picked["label"], "вручную")
        self.assertEqual(picked["value"], 5.9)
        self.assertEqual(picked["read_at"], None)
        self.assertIn("источник не ответил", picked["flags"])

    def test_partial_live_answer_without_value_falls_back(self):
        picked = resolve({"source": "x", "read_at": "y"}, 11.0)
        self.assertEqual(picked["label"], "вручную")
        self.assertEqual(picked["value"], 11.0)

    def test_farm_value_uses_30d_mean_with_flags(self):
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[FABLES_ETH_USDG])
        picked = resolve(farm, 11.0, value_key="apy_mean30d_pct",
                         manual_label="вручную из config.py",
                         extra_flags=flags_of(farm))
        self.assertEqual(picked["label"], "сеть")
        self.assertAlmostEqual(picked["value"], 224.76613, places=4)
        self.assertEqual(picked["flags"], ["эмиссия", "выброс"])

    def test_farm_fallback_when_pool_missing(self):
        farm = read_fables_farm_apy([("ETH", "USDG")], pools=[])
        picked = resolve(farm, 11.0, value_key="apy_mean30d_pct")
        self.assertEqual(picked["label"], "вручную")
        self.assertEqual(picked["value"], 11.0)


class RateFieldsFallbackTest(unittest.TestCase):
    """P03: что подставляется в поля дашборда — живое число или ручное с меткой."""

    def test_both_live_are_labelled_network(self):
        fields = rate_fields(LIVE_BORROW, FABLES_FARM)
        self.assertEqual(fields["borrow"]["label"], "сеть")
        self.assertEqual(fields["farm"]["label"], "сеть")
        self.assertAlmostEqual(fields["borrow"]["value"], 4.1474, places=4)
        self.assertAlmostEqual(fields["farm"]["value"], 224.76613, places=4)

    def test_both_manual_when_network_silent(self):
        fields = rate_fields(None, None)
        self.assertEqual(fields["borrow"]["label"], "вручную")
        self.assertEqual(fields["farm"]["label"], "вручную")
        self.assertEqual(fields["borrow"]["value"], float(RATES["manual"]["borrow_apy"]))
        self.assertEqual(fields["farm"]["value"], float(RATES["manual"]["farm_apy"]))
        self.assertIn("источник не ответил", fields["borrow"]["flags"])
        self.assertIsNone(fields["farm_live_pct"])

    def test_mixed_when_only_farm_is_down(self):
        fields = rate_fields(LIVE_BORROW, None)
        self.assertEqual(fields["borrow"]["label"], "сеть")
        self.assertEqual(fields["farm"]["label"], "вручную")

    def test_farm_field_shows_live_value_apart_from_carry_value(self):
        fields = rate_fields(LIVE_BORROW, FABLES_FARM)
        self.assertAlmostEqual(fields["farm"]["value"], 224.76613, places=4)
        self.assertAlmostEqual(fields["farm_live_pct"], 295.3656, places=4)
        self.assertIn("эмиссия", fields["farm"]["flags"])


class SnapshotFallbackPairTest(unittest.TestCase):
    def test_pair_from_config_used_when_wallet_has_no_farm(self):
        captured = {}

        def fake_farm(pairs, chain=None):
            captured["pairs"] = list(pairs)
            return {"apy_mean30d_pct": 1.0, "apy_live_pct": 2.0, "outlier": False,
                    "source": "x", "read_at": None}

        with mock.patch.object(rates_module, "read_aave_borrow_apy", return_value=LIVE_BORROW), \
                mock.patch.object(rates_module, "read_fables_farm_apy", side_effect=fake_farm):
            got = rates_module.snapshot([])

        self.assertEqual(captured["pairs"], [tuple(RATES["fallback_pair"])])
        self.assertIn("config", got["pair_source"])
        self.assertEqual(got["borrow"]["apy_pct"], 4.1474)

    def test_reason_recorded_when_pool_does_not_match(self):
        with mock.patch.object(rates_module, "read_aave_borrow_apy", return_value=None), \
                mock.patch.object(rates_module, "read_fables_farm_apy", return_value=None):
            got = rates_module.snapshot([])
        self.assertIsNone(got["farm"])
        self.assertIn("не сопоставился", got["farm_reason"])
        self.assertIsNone(got["borrow"])


if __name__ == "__main__":
    unittest.main()
