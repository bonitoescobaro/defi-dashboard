"""Тесты доходности фарма: сеть подменяется заглушками.

Проверяем то, что ломается тихо: сопоставление пула, разбор ответа, честный
None вместо выдуманного числа, метки в интерфейсе и отсутствие эмиссии.
"""

from __future__ import annotations

import unittest
from unittest import mock

from src import rates as rates_module
from src.config import RATES
from src.rates import (
    FABLES_POOLS,
    age_hours,
    farm_pairs_from_positions,
    fetch_pool_stats,
    mean_daily_fees,
    my_farm_position,
    pool_id_for_pair,
    rate_fields,
    read_fables_fee_apy,
    resolve,
    snapshot,
)

POOL_ID = next(iter(FABLES_POOLS.values()))

# Ответ PoolStats, снятый с живого сайта 13.12.2026.
STATS = {
    POOL_ID: {
        "tvlUsd": 3469846.5762614445,
        "activeTvlUsd": 753763.115977589,
        "volumeUsd": 1787536.696863,
        "volume30dUsd": 121298882.84389602,
        "aprPct": 70.3974283663395,
        "feesUsd": 1453.7804099238679,
    }
}

ROWS = [
    {"protocol": "fables", "symbol": "ETH", "kind": "deposit", "usd": 78.42},
    {"protocol": "fables", "symbol": "USDG", "kind": "deposit", "usd": 184.05},
]

# Дневная история: последняя точка — неполные сутки, поэтому среднее по 100..108.
POINTS = [[i, 0.0, float(99 + i)] for i in range(1, 11)]


class PoolIdTest(unittest.TestCase):
    def test_known_pair_maps_to_pool(self):
        self.assertEqual(pool_id_for_pair(("ETH", "USDG")), POOL_ID)

    def test_order_and_case_do_not_matter(self):
        self.assertEqual(pool_id_for_pair(("usdg", "eth")), POOL_ID)

    def test_unknown_pair_is_none(self):
        self.assertIsNone(pool_id_for_pair(("ETH", "USDC")))

    def test_incomplete_pair_is_none(self):
        self.assertIsNone(pool_id_for_pair(("ETH",)))
        self.assertIsNone(pool_id_for_pair(None))


class FarmPairsTest(unittest.TestCase):
    def test_pair_from_wallet_positions(self):
        self.assertEqual(farm_pairs_from_positions(ROWS), [("ETH", "USDG")])

    def test_single_token_has_no_pair(self):
        self.assertEqual(farm_pairs_from_positions(ROWS[:1]), [])

    def test_rewards_alone_do_not_make_a_pair(self):
        rows = [dict(r, kind="reward") for r in ROWS]
        self.assertEqual(farm_pairs_from_positions(rows), [])

    def test_other_project_ignored(self):
        rows = [dict(r, protocol="aave") for r in ROWS]
        self.assertEqual(farm_pairs_from_positions(rows), [])


class ReadFeeApyTest(unittest.TestCase):
    def test_fee_apy_and_pool_shape(self):
        got = read_fables_fee_apy(("ETH", "USDG"), stats=STATS)
        self.assertAlmostEqual(got["fee_apy_pct"], 70.3974283663395, places=6)
        self.assertAlmostEqual(got["tvl_usd"], 3469846.5762614445, places=2)
        self.assertAlmostEqual(got["active_share_pct"], 21.7232, places=3)
        self.assertIn("Fables PoolStats", got["source"])
        self.assertIn("ETH/USDG", got["source"])

    def test_no_emission_anywhere_in_result(self):
        got = read_fables_fee_apy(("ETH", "USDG"), stats=STATS)
        self.assertFalse([k for k in got if "emission" in k.lower()])

    def test_pool_absent_is_none(self):
        self.assertIsNone(read_fables_fee_apy(("ETH", "USDG"), stats={}))

    def test_missing_apr_is_none(self):
        stats = {POOL_ID: {"tvlUsd": 100.0}}
        self.assertIsNone(read_fables_fee_apy(("ETH", "USDG"), stats=stats))

    def test_broken_entry_is_none(self):
        self.assertIsNone(read_fables_fee_apy(("ETH", "USDG"), stats={POOL_ID: "мусор"}))

    def test_unknown_pair_needs_no_network(self):
        self.assertIsNone(read_fables_fee_apy(("ETH", "USDC"), stats=STATS))


class FetchPoolStatsTest(unittest.TestCase):
    def test_success_returns_pools(self):
        pools = fetch_pool_stats(opener=lambda url, timeout: {"pools": STATS})
        self.assertEqual(pools, STATS)

    def test_bad_payload_raises(self):
        with self.assertRaises(RuntimeError):
            fetch_pool_stats(opener=lambda url, timeout: {"data": []}, tries=1)

    def test_retries_then_raises(self):
        calls = []

        def boom(url, timeout):
            calls.append(url)
            raise TimeoutError("сеть молчит")

        with mock.patch.object(rates_module.time, "sleep"):
            with self.assertRaises(RuntimeError):
                fetch_pool_stats(opener=boom, tries=3)
        self.assertEqual(len(calls), 3)


class ResolveTest(unittest.TestCase):
    def test_live_value_labelled_network(self):
        live = read_fables_fee_apy(("ETH", "USDG"), stats=STATS)
        got = resolve(live, 70.5)
        self.assertAlmostEqual(got["value"], 70.3974283663395, places=6)
        self.assertEqual(got["label"], "сеть")
        self.assertTrue(any("в диапазоне" in f for f in got["flags"]))
        self.assertIsNotNone(got["read_at"])

    def test_silent_network_falls_back_to_manual(self):
        got = resolve(None, 70.5)
        self.assertEqual(got["value"], 70.5)
        self.assertEqual(got["label"], "вручную")
        self.assertEqual(got["flags"], ["источник не ответил"])
        self.assertIsNone(got["read_at"])


class RateFieldsTest(unittest.TestCase):
    def test_only_farm_field_remains(self):
        self.assertEqual(set(rate_fields(None)), {"farm"})

    def test_farm_field_live(self):
        live = read_fables_fee_apy(("ETH", "USDG"), stats=STATS)
        self.assertEqual(rate_fields(live)["farm"]["label"], "сеть")

    def test_farm_field_manual_when_network_silent(self):
        got = rate_fields(None)["farm"]
        self.assertEqual(got["label"], "вручную")
        self.assertEqual(got["value"], float(RATES["manual"]["farm_apy"]))


class MeanDailyFeesTest(unittest.TestCase):
    def test_last_partial_day_is_excluded(self):
        points = [[1, 0.0, 10.0], [2, 0.0, 20.0], [3, 0.0, 999.0]]
        self.assertAlmostEqual(mean_daily_fees(points), 15.0, places=6)

    def test_window_keeps_the_last_days(self):
        points = [[i, 0.0, float(i)] for i in range(1, 11)]
        # без последней точки остаётся 1..9, из них последние два — 8 и 9
        self.assertAlmostEqual(mean_daily_fees(points, days=2), 8.5, places=6)

    def test_wrapped_entry_shape_is_accepted(self):
        wrapped = {"points": [[1, 0.0, 10.0], [2, 0.0, 20.0], [3, 0.0, 999.0]]}
        self.assertAlmostEqual(mean_daily_fees(wrapped), 15.0, places=6)

    def test_too_short_history_is_none(self):
        self.assertIsNone(mean_daily_fees([[1, 0.0, 5.0]]))
        self.assertIsNone(mean_daily_fees([]))
        self.assertIsNone(mean_daily_fees(None))

    def test_broken_points_are_skipped(self):
        points = [[1, 0.0, 10.0], [2, 0.0, "мусор"], [3, 0.0, 20.0], [4, 0.0, 30.0]]
        self.assertAlmostEqual(mean_daily_fees(points), 15.0, places=6)


class MyFarmPositionTest(unittest.TestCase):
    FARM = {"active_tvl_usd": 752156.0, "tvl_usd": 3478315.0, "fee_apy_pct": 72.47}
    ROWS_POS = [
        {"protocol": "fables", "symbol": "USDG", "kind": "deposit", "usd": 184.05},
        {"protocol": "fables", "symbol": "ETH", "kind": "deposit", "usd": 78.42},
        {"protocol": "fables", "symbol": "ETH", "kind": "reward", "usd": 0.03},
    ]

    def test_position_income_and_share(self):
        got = my_farm_position(self.ROWS_POS, self.FARM, 7806.0)
        self.assertAlmostEqual(got["total_usd"], 262.47, places=6)
        self.assertAlmostEqual(got["share_of_active_pct"], 0.034896, places=5)
        self.assertAlmostEqual(got["daily_usd"], 2.724, places=3)
        self.assertAlmostEqual(got["monthly_usd"], 81.72, places=2)
        self.assertAlmostEqual(got["annual_usd"], 994.24, places=1)

    def test_rewards_are_not_part_of_the_position(self):
        got = my_farm_position(self.ROWS_POS, self.FARM, 7806.0)
        self.assertAlmostEqual(sum(got["parts"].values()), 262.47, places=6)
        self.assertNotIn(0.03, got["parts"].values())

    def test_other_protocols_ignored(self):
        rows = [dict(r, protocol="aave") for r in self.ROWS_POS]
        self.assertIsNone(my_farm_position(rows, self.FARM, 7806.0))

    def test_no_position_is_none(self):
        self.assertIsNone(my_farm_position([], self.FARM, 7806.0))

    def test_missing_active_tvl_kills_share_and_income(self):
        got = my_farm_position(self.ROWS_POS, {"tvl_usd": 100.0}, 7806.0)
        self.assertAlmostEqual(got["total_usd"], 262.47, places=6)
        self.assertIsNone(got["share_of_active_pct"])
        self.assertIsNone(got["daily_usd"])

    def test_missing_fees_keeps_share_but_no_income(self):
        got = my_farm_position(self.ROWS_POS, self.FARM, None)
        self.assertIsNotNone(got["share_of_active_pct"])
        self.assertIsNone(got["daily_usd"])
        self.assertIsNone(got["monthly_usd"])


class SnapshotTest(unittest.TestCase):
    def _run(self, rows, farm):
        with mock.patch.object(rates_module, "read_fables_fee_apy", return_value=farm), \
             mock.patch.object(rates_module, "fetch_pool_history", return_value={POOL_ID: POINTS}), \
             mock.patch("src.zerion._position_rows", return_value=rows):
            return snapshot(["0xabc"])

    def test_pair_from_wallet_when_positions_have_it(self):
        got = self._run(ROWS, {"fee_apy_pct": 70.4, "pool_id": POOL_ID,
                               "active_tvl_usd": 752156.0})
        self.assertEqual(got["pairs"], [("ETH", "USDG")])
        self.assertIn("кошелька", got["pair_source"])
        self.assertEqual(got["farm"]["fee_apy_pct"], 70.4)
        self.assertAlmostEqual(got["daily_fees_usd"], 104.0, places=6)
        self.assertIsNotNone(got["position"])

    def test_config_pair_used_when_wallet_has_no_farm(self):
        got = self._run([], {"fee_apy_pct": 70.4, "pool_id": POOL_ID})
        self.assertEqual(got["pairs"], [tuple(RATES["fallback_pair"])])
        self.assertIn("config.py", got["pair_source"])
        self.assertIsNone(got["position"])

    def test_reason_recorded_when_pool_does_not_match(self):
        with mock.patch.object(rates_module, "read_fables_fee_apy", return_value=None):
            got = snapshot([])
        self.assertIsNone(got["farm"])
        self.assertIn("не сопоставился", got["farm_reason"])

    def test_network_error_is_recorded_not_raised(self):
        with mock.patch.object(rates_module, "read_fables_fee_apy",
                               side_effect=RuntimeError("нет ответа")):
            got = snapshot([])
        self.assertIsNone(got["farm"])
        self.assertIn("RuntimeError", got["farm_reason"])

    def test_broken_history_does_not_kill_the_position(self):
        with mock.patch.object(rates_module, "read_fables_fee_apy",
                               return_value={"fee_apy_pct": 70.4, "pool_id": POOL_ID,
                                             "active_tvl_usd": 752156.0}), \
             mock.patch.object(rates_module, "fetch_pool_history",
                               side_effect=RuntimeError("история недоступна")), \
             mock.patch("src.zerion._position_rows", return_value=ROWS):
            got = snapshot(["0xabc"])
        self.assertIsNotNone(got["farm"])
        self.assertIn("история", got["farm_reason"])
        self.assertIsNotNone(got["position"])
        self.assertIsNone(got["position"]["daily_usd"])
        self.assertIsNotNone(got["position"]["share_of_active_pct"])


class AgeHoursTest(unittest.TestCase):
    def test_fresh_stamp_is_young(self):
        got = age_hours(resolve(None, 1.0)["read_at"] or "2026-12-13T00:00:00+00:00")
        self.assertIsNotNone(got)

    def test_broken_stamp_is_none(self):
        self.assertIsNone(age_hours("не дата"))
        self.assertIsNone(age_hours(None))


if __name__ == "__main__":
    unittest.main()
