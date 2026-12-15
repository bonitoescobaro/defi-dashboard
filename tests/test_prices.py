"""Тесты источников цены: CoinMarketCap с запасным DeFiLlama."""

from __future__ import annotations

import unittest
from unittest import mock

from src import prices


class LlamaPricesTest(unittest.TestCase):
    def test_parses_prices_from_coins_map(self):
        payload = {"coins": {"coingecko:ethereum": {"price": 1373.4, "symbol": "ETH"},
                             "coingecko:bitcoin": {"price": 44411.0, "symbol": "BTC"}}}
        with mock.patch.object(prices.requests, "get") as get:
            get.return_value.raise_for_status = lambda: None
            get.return_value.json = lambda: payload
            result, error = prices.get_llama_prices(["ETH", "BTC"])
        self.assertIsNone(error)
        self.assertAlmostEqual(result["ETH"], 1373.4)
        self.assertAlmostEqual(result["BTC"], 44411.0)

    def test_unknown_asset_is_reported(self):
        result, error = prices.get_llama_prices(["DOGE"])
        self.assertEqual(result, {})
        self.assertIn("DeFiLlama", error or "")

    def test_empty_response_is_an_error(self):
        with mock.patch.object(prices.requests, "get") as get:
            get.return_value.raise_for_status = lambda: None
            get.return_value.json = lambda: {"coins": {}}
            result, error = prices.get_llama_prices(["ETH"])
        self.assertEqual(result, {})
        self.assertIn("пустой ответ", error or "")

    def test_network_failure_is_an_error_not_an_exception(self):
        with mock.patch.object(prices.requests, "get", side_effect=RuntimeError("timeout")):
            result, error = prices.get_llama_prices(["ETH"])
        self.assertEqual(result, {})
        self.assertIn("DeFiLlama", error or "")


class GetPricesTest(unittest.TestCase):
    IDS = {"ETH": 1027, "BTC": 1}

    def test_cmc_first(self):
        cmc = {1027: {"symbol": "ETH", "price": 1400.0}, 1: {"symbol": "BTC", "price": 45000.0}}
        with mock.patch.object(prices, "get_quotes_by_ids", return_value=(cmc, None)), \
             mock.patch.object(prices, "get_llama_prices") as llama:
            result, source, error = prices.get_prices(self.IDS)
        self.assertEqual(source, "CoinMarketCap")
        self.assertIsNone(error)
        self.assertAlmostEqual(result["ETH"], 1400.0)
        llama.assert_not_called()

    def test_falls_back_to_llama(self):
        with mock.patch.object(prices, "get_quotes_by_ids", return_value=({}, "нет ключа")), \
             mock.patch.object(prices, "get_llama_prices",
                               return_value=({"ETH": 1370.0, "BTC": 44000.0}, None)):
            result, source, error = prices.get_prices(self.IDS)
        self.assertEqual(source, "DeFiLlama")
        self.assertIsNone(error)
        self.assertAlmostEqual(result["ETH"], 1370.0)

    def test_partial_cmc_answer_keeps_what_came(self):
        cmc = {1027: {"symbol": "ETH", "price": 1400.0}}
        with mock.patch.object(prices, "get_quotes_by_ids", return_value=(cmc, None)):
            result, source, error = prices.get_prices(self.IDS)
        self.assertEqual(result, {"ETH": 1400.0})
        self.assertEqual(source, "CoinMarketCap")

    def test_both_sources_down_gives_both_errors(self):
        with mock.patch.object(prices, "get_quotes_by_ids", return_value=({}, "CMC упал")), \
             mock.patch.object(prices, "get_llama_prices", return_value=({}, "DeFiLlama упал")):
            result, source, error = prices.get_prices(self.IDS)
        self.assertEqual(result, {})
        self.assertEqual(source, "")
        self.assertIn("CMC упал", error or "")
        self.assertIn("DeFiLlama упал", error or "")


if __name__ == "__main__":
    unittest.main()
