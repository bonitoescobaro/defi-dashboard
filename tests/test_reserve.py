"""Резерв стейблов: что считается, что нет."""

from __future__ import annotations

import unittest

from src.reserve import reserve, status


def item(symbol, qty, usd, protocol, chain="arbitrum", kind="deposit"):
    return {"symbol": symbol, "qty": qty, "usd": usd, "protocol": protocol,
            "chain": chain, "kind": kind}


def snapshot(items):
    groups = {}
    for it in items:
        groups.setdefault(it["symbol"], {"usd": 0.0, "items": []})
        groups[it["symbol"]]["items"].append(it)
        groups[it["symbol"]]["usd"] += it["usd"]
    return {"groups": groups}


class ReserveTest(unittest.TestCase):
    def test_wallet_and_lending_count(self):
        bal = snapshot([
            item("USDC", 144.2242, 144.18, "Aave V3"),
            item("USDC", 0.1262, 0.13, "кошелёк", kind="wallet"),
        ])
        r = reserve(bal)
        self.assertAlmostEqual(r["total_usd"], 144.31, places=2)
        self.assertAlmostEqual(r["free_usd"], 0.13, places=2)
        self.assertAlmostEqual(r["protocol_usd"], 144.18, places=2)

    def test_pool_capital_is_not_reserve(self):
        """$218 в пуле Aerodrome — капитал стратегии, а не запас."""
        bal = snapshot([
            item("USDC", 218.5153, 218.45, "Aero", chain="base"),
            item("USDC", 144.2242, 144.18, "Aave V3"),
        ])
        r = reserve(bal)
        self.assertAlmostEqual(r["total_usd"], 144.18, places=2)
        self.assertAlmostEqual(r["other_usd"], 218.45, places=2)
        self.assertEqual([i["protocol"] for i in r["items"]], ["Aave V3"])

    def test_rewards_and_stakes_are_not_reserve(self):
        bal = snapshot([
            item("USDC", 0.6826, 0.68, "Aero", kind="reward"),
            item("USDC", 0.0001, 0.00, "DeltaPrime", kind="staked"),
            item("USDT", 0.0175, 0.02, "lendle.xyz", kind="reward"),
        ])
        r = reserve(bal)
        self.assertEqual(r["total_usd"], 0.0)

    def test_prediction_market_is_not_reserve(self):
        bal = snapshot([item("USDC", 0.416, 0.42, "Polymarket", chain="polygon")])
        r = reserve(bal)
        self.assertEqual(r["total_usd"], 0.0)

    def test_symbols_are_summed(self):
        bal = snapshot([
            item("USDC", 10.0, 10.0, "Aave V3"),
            item("USDT", 5.0, 5.0, "кошелёк", kind="wallet"),
            item("DAI", 7.0, 7.0, "Spark"),
        ])
        self.assertAlmostEqual(reserve(bal)["total_usd"], 22.0)

    def test_unknown_protocol_is_listed_but_not_counted(self):
        bal = snapshot([item("USDC", 1.0, 1.0, "Umami Finance")])
        r = reserve(bal)
        self.assertEqual(r["total_usd"], 0.0)
        self.assertEqual([i["protocol"] for i in r["other_items"]], ["Umami Finance"])

    def test_eurc_is_not_a_dollar_stable(self):
        bal = snapshot([item("EURC", 4.28, 4.57, "Aero", chain="base")])
        self.assertEqual(reserve(bal)["other_usd"], 0.0)
        self.assertEqual(reserve(bal)["total_usd"], 0.0)


class StatusTest(unittest.TestCase):
    def test_shortfall_to_lower_norm(self):
        st = status(144.31, 4375.0)
        self.assertAlmostEqual(st["share_pct"], 3.30, places=1)
        self.assertAlmostEqual(st["shortfall_usd"], 293.19, places=1)
        self.assertFalse(st["norm_reached"])
        self.assertFalse(st["over"])

    def test_norm_reached_and_above(self):
        st = status(900.0, 4000.0)
        self.assertTrue(st["norm_reached"])
        self.assertEqual(st["shortfall_usd"], 0.0)
        self.assertTrue(st["over"])

    def test_no_equity_is_not_a_division_error(self):
        st = status(100.0, None)
        self.assertIsNone(st["share_pct"])
        self.assertIsNone(st["shortfall_usd"])
        st0 = status(100.0, 0.0)
        self.assertIsNone(st0["share_pct"])


if __name__ == "__main__":
    unittest.main()
