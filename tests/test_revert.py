"""Тесты сравнения пулов по доходности на единицу ликвидности."""

from __future__ import annotations

import unittest
from unittest import mock

from src import revert


class LiquidityPerDollarTest(unittest.TestCase):
    def test_symmetric_range_at_geometric_mean(self):
        # p = √(0,5·2), полоса 0,5…2 → знаменатель 2−√0,5−√0,5 = 0,5858
        l_per_usd = revert.liquidity_per_dollar(1.0, 0.5, 2.0)
        assert l_per_usd is not None
        self.assertAlmostEqual(l_per_usd, 1.7071, places=4)

    def test_narrower_range_gives_more_liquidity_per_dollar(self):
        wide = revert.liquidity_per_dollar(1471.0, 900.0, 1800.0)
        narrow = revert.liquidity_per_dollar(1471.0, 1300.0, 1700.0)
        assert wide is not None and narrow is not None
        self.assertGreater(narrow, wide)
        # 900–1800 при 1471: полоса почти в 2,5 раза шире, L на $1 в 2,4 раза меньше
        self.assertAlmostEqual(wide, 0.0831, places=3)

    def test_price_outside_range_gives_none(self):
        self.assertIsNone(revert.liquidity_per_dollar(800.0, 900.0, 1800.0))
        self.assertIsNone(revert.liquidity_per_dollar(2000.0, 900.0, 1800.0))

    def test_broken_prices_give_none(self):
        self.assertIsNone(revert.liquidity_per_dollar(1471.0, 0.0, 1800.0))
        self.assertIsNone(revert.liquidity_per_dollar(1471.0, 1800.0, 900.0))


class SummarizeDaysTest(unittest.TestCase):
    def test_empty_history(self):
        self.assertEqual(revert.summarize_days([]), {})

    def test_window_averages(self):
        rows = [
            {"date": 1797120000, "feesUSD": "30", "tvlUSD": "1000", "volumeUSD": "300",
             "liquidity": "1000"},
            {"date": 1797033600, "feesUSD": "10", "tvlUSD": "2000", "volumeUSD": "100",
             "liquidity": "3000"},
        ]
        window = revert.summarize_days(rows)
        self.assertEqual(window["fees"], 40.0)
        self.assertEqual(window["avg_liq"], 2000.0)
        self.assertEqual(window["avg_tvl"], 1500.0)
        self.assertEqual(window["volume"], 400.0)
        self.assertEqual(window["span"], 2.0)
        self.assertAlmostEqual(window["apr_tvl"], 40 / 1500 * 365 / 2 * 100, places=6)

    def test_missing_fields_do_not_break(self):
        window = revert.summarize_days([{"date": 100, "feesUSD": None, "liquidity": None,
                                         "tvlUSD": None, "volumeUSD": None}])
        self.assertEqual(window["fees"], 0.0)
        self.assertIsNone(window["apr_tvl"])


class RatePerLiquidityTest(unittest.TestCase):
    def test_scaling_of_raw_liquidity(self):
        window = {"fees": 30.0, "span": 30.0, "avg_liq": 1e12}
        # 1e12 сырых при десятичных 18/6 — это «человеческая» единица
        self.assertAlmostEqual(revert.rate_per_liquidity(window, (18, 6)), 1.0, places=6)

    def test_other_decimals_shift_the_scale(self):
        window = {"fees": 30.0, "span": 30.0, "avg_liq": 1e12}
        # десятичные 8/18 → экспонента 13, значит ликвидность в 10 раз меньше
        self.assertAlmostEqual(revert.rate_per_liquidity(window, (8, 18)), 10.0, places=6)

    def test_no_liquidity_gives_none(self):
        self.assertIsNone(revert.rate_per_liquidity({"fees": 10.0, "span": 3.0, "avg_liq": 0}))
        self.assertIsNone(revert.rate_per_liquidity({}))


class ImpliedAprTest(unittest.TestCase):
    def test_apr_scales_with_range_width(self):
        wide = revert.implied_apr(0.018, 1471.0, 900.0, 1800.0)
        narrow = revert.implied_apr(0.018, 1471.0, 1300.0, 1700.0)
        l_per_usd = revert.liquidity_per_dollar(1471.0, 900.0, 1800.0)
        assert wide is not None and narrow is not None and l_per_usd is not None
        self.assertAlmostEqual(wide, 0.018 * l_per_usd * 365 * 100, places=6)
        self.assertGreater(narrow, wide)

    def test_no_rate_gives_none(self):
        self.assertIsNone(revert.implied_apr(None, 1471.0, 900.0, 1800.0))


class CompareTest(unittest.TestCase):
    POOLS = [{"id": "positions:uniswapv3:4663__0xabc", "chainId": 4663, "feeTier": "3000",
              "token0": {"symbol": "WETH", "decimals": 18},
              "token1": {"symbol": "USDG", "decimals": 6}}]
    DAYS = [{"date": 1797120000, "feesUSD": "1496", "tvlUSD": "1000000",
             "volumeUSD": "500000", "liquidity": "1e17"},
            {"date": 1797033600, "feesUSD": "1496", "tvlUSD": "1000000",
             "volumeUSD": "500000", "liquidity": "1e17"}]

    def test_rows_sorted_and_apr_counted(self):
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=revert.summarize_days(self.DAYS)):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",), days=2)
        self.assertEqual(len(result["rows"]), 1)
        row = result["rows"][0]
        self.assertEqual(row["pair"], "WETH/USDG")
        self.assertEqual(row["fee_pct"], 0.3)
        well = revert.liquidity_per_dollar(1471.0, 900.0, 1800.0)
        assert well is not None
        self.assertAlmostEqual(row["per_l_day"], 1496 / 1e5, places=6)
        self.assertAlmostEqual(row["apr_range"], row["per_l_day"] * well * 365 * 100, places=6)
        self.assertIs(result["best"], row)

    def test_network_silent_gives_reason_not_exception(self):
        with mock.patch.object(revert, "fetch_pools", side_effect=RuntimeError("timeout")):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",))
        self.assertEqual(result["rows"], [])
        self.assertIsNone(result["best"])
        self.assertIn("timeout", result["reason"])

    def test_thin_pool_is_dropped_with_reason(self):
        thin = [{"date": 1797120000, "feesUSD": "5", "tvlUSD": "10000",
                 "volumeUSD": "100", "liquidity": "1e15"}]
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=revert.summarize_days(thin)):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",), days=1)
        self.assertEqual(result["rows"], [])
        self.assertIn("тоньше", result["reason"])

    def test_price_outside_range_keeps_rows_but_no_apr(self):
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=revert.summarize_days(self.DAYS)):
            result = revert.compare(2500.0, 900.0, 1800.0, chains=("robinhood",), days=2)
        self.assertEqual(len(result["rows"]), 1)
        self.assertIsNone(result["rows"][0]["apr_range"])
        self.assertIsNone(result["per_dollar"])


if __name__ == "__main__":
    unittest.main()
