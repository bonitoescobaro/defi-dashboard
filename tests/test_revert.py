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


class LiquidityFromPositionTest(unittest.TestCase):
    def test_recovers_liquidity_inside_range(self):
        price, low, high = 1471.0, 900.0, 1800.0
        liquidity = 22.0
        amount1 = liquidity * (price ** 0.5 - low ** 0.5)
        amount0 = liquidity * (1 / price ** 0.5 - 1 / high ** 0.5)
        found = revert.liquidity_from_position(price, low, high, amount0, amount1)
        assert found is not None
        self.assertAlmostEqual(found, liquidity, places=6)

    def test_position_below_range_is_all_in_base(self):
        liquidity = 22.0
        low, high = 900.0, 1800.0
        amount0 = liquidity * (1 / low ** 0.5 - 1 / high ** 0.5)
        found = revert.liquidity_from_position(500.0, low, high, amount0, 0.0)
        assert found is not None
        self.assertAlmostEqual(found, liquidity, places=6)

    def test_position_above_range_is_all_in_quote(self):
        liquidity = 22.0
        low, high = 900.0, 1800.0
        amount1 = liquidity * (high ** 0.5 - low ** 0.5)
        found = revert.liquidity_from_position(2500.0, low, high, 0.0, amount1)
        assert found is not None
        self.assertAlmostEqual(found, liquidity, places=6)

    def test_broken_input_gives_none(self):
        self.assertIsNone(revert.liquidity_from_position(1471.0, 1800.0, 900.0, 1.0, 1.0))
        self.assertIsNone(revert.liquidity_from_position(0.0, 900.0, 1800.0, 1.0, 1.0))


class BacktestRowsTest(unittest.TestCase):
    ROWS = [
        {"date": 1797120000, "feesUSD": "1000", "liquidity": "1e16", "tick": "-203300"},
        {"date": 1797033600, "feesUSD": "1000", "liquidity": "2e16", "tick": "-203400"},
        {"date": 1796947200, "feesUSD": "1000", "liquidity": "2e16", "tick": "-100"},
    ]

    def test_fee_share_scales_with_liquidity(self):
        result = revert.backtest_rows(self.ROWS, -204000, -203000, 20.0, 260.0, windows=(7,))
        # первый день: доля 20/10000 от $1000 = $2, второй: 20/20000 от $1000 = $1
        self.assertAlmostEqual(result[7]["fees_usd"], 3.0, places=6)
        self.assertEqual(result[7]["in_range_days"], 2)
        self.assertEqual(result[7]["days"], 3.0)
        self.assertAlmostEqual(result[7]["apr_pct"], 3.0 / 260.0 * 365 / 3 * 100, places=6)

    def test_out_of_range_days_earn_nothing(self):
        result = revert.backtest_rows(self.ROWS, -204000, -203000, 20.0, 260.0, windows=(30,))
        self.assertEqual(result[30]["in_range_days"], 2)

    def test_all_days_out_of_range_gives_zero(self):
        result = revert.backtest_rows(self.ROWS, -100000, -50000, 20.0, 260.0, windows=(7,))
        self.assertEqual(result[7]["fees_usd"], 0.0)
        self.assertEqual(result[7]["in_range_days"], 0)
        self.assertEqual(result[7]["apr_pct"], 0.0)

    def test_windows_are_sliced(self):
        result = revert.backtest_rows(self.ROWS, -204000, -203000, 20.0, 260.0, windows=(1, 2, 3))
        self.assertEqual(result[1]["days"], 1.0)
        self.assertEqual(result[2]["in_range_days"], 2)
        self.assertEqual(result[3]["in_range_days"], 2)

    def test_zero_capital_gives_no_apr(self):
        result = revert.backtest_rows(self.ROWS, -204000, -203000, 20.0, 0.0, windows=(7,))
        self.assertIsNone(result[7]["apr_pct"])


class CompareTest(unittest.TestCase):
    POOLS = [{"id": "positions:uniswapv3:4663__0xabc", "chainId": 4663, "feeTier": "3000",
              "token0": {"symbol": "WETH", "decimals": 18},
              "token1": {"symbol": "USDG", "decimals": 6}}]
    DAYS = [{"date": 1797120000, "feesUSD": "1496", "tvlUSD": "1000000",
             "volumeUSD": "500000", "liquidity": "1e17", "tick": "-203300"},
            {"date": 1797033600, "feesUSD": "1496", "tvlUSD": "1000000",
             "volumeUSD": "500000", "liquidity": "1e17", "tick": "-203400"}]

    def test_rows_sorted_and_apr_counted(self):
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=self.DAYS):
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
        self.assertIsNone(row["backtest"])
        self.assertEqual(sorted(row["apr_windows"]), [7, 30, 90, 180])

    def test_position_adds_backtest(self):
        position = {"tick_lower": -204000, "tick_upper": -203000, "liquidity": 20.0,
                    "capital_usd": 260.0, "decimals": (18, 6)}
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=self.DAYS):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",),
                                    days=2, position=position)
        backtest = result["rows"][0]["backtest"]
        assert backtest is not None
        self.assertEqual(backtest[7]["in_range_days"], 2)
        # два дня по $1496 и ликвидности 1e17 (человеческой 1e5): доля 20/1e5 с каждого дня
        self.assertAlmostEqual(backtest[7]["fees_usd"], 2 * 1496 * 20 / 1e5, places=6)

    def test_position_with_other_decimals_is_skipped(self):
        position = {"tick_lower": -204000, "tick_upper": -203000, "liquidity": 20.0,
                    "capital_usd": 260.0, "decimals": (8, 18)}
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=self.DAYS):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",),
                                    days=2, position=position)
        self.assertIsNone(result["rows"][0]["backtest"])

    def test_network_silent_gives_reason_not_exception(self):
        with mock.patch.object(revert, "fetch_pools", side_effect=RuntimeError("timeout")):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",))
        self.assertEqual(result["rows"], [])
        self.assertIsNone(result["best"])
        self.assertIn("timeout", result["reason"])

    def test_thin_pool_is_dropped_with_reason(self):
        thin = [{"date": 1797120000, "feesUSD": "5", "tvlUSD": "10000",
                 "volumeUSD": "100", "liquidity": "1e15", "tick": "-203300"}]
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=thin):
            result = revert.compare(1471.0, 900.0, 1800.0, chains=("robinhood",), days=1)
        self.assertEqual(result["rows"], [])
        self.assertIn("тоньше", result["reason"])

    def test_price_outside_range_keeps_rows_but_no_apr(self):
        with mock.patch.object(revert, "fetch_pools", return_value=self.POOLS), \
             mock.patch.object(revert, "pool_window", return_value=self.DAYS):
            result = revert.compare(2500.0, 900.0, 1800.0, chains=("robinhood",), days=2)
        self.assertEqual(len(result["rows"]), 1)
        self.assertIsNone(result["rows"][0]["apr_range"])
        self.assertIsNone(result["per_dollar"])


if __name__ == "__main__":
    unittest.main()
