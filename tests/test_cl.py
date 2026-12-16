"""Тесты чтения NFT-позиций (Uniswap V3 и Aerodrome Slipstream) с цепи."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from src import cl

Q128 = 1 << 128


def word(value: int) -> str:
    return f"{value & ((1 << 256) - 1):064x}"


def addr_word(address: str) -> str:
    return address.lower().replace("0x", "").rjust(64, "0")


class FeeGrowthInsideTest(unittest.TestCase):
    """Правило пула: ошибка здесь тихо искажает комиссии, не ломая вывод."""

    def test_below_range_counts_only_lower_outside(self):
        self.assertEqual(cl.fee_growth_inside(100, 200, 300, 1000, 40, 500), 960)

    def test_above_range_counts_only_upper_outside(self):
        self.assertEqual(cl.fee_growth_inside(400, 200, 300, 1000, 40, 500), 500)

    def test_inside_range_subtracts_both_outsides(self):
        self.assertEqual(cl.fee_growth_inside(250, 200, 300, 1000, 40, 500), 460)

    def test_at_upper_boundary_is_above(self):
        self.assertEqual(cl.fee_growth_inside(300, 200, 300, 1000, 40, 500), 500)


class UncollectedTest(unittest.TestCase):
    def test_liquidity_times_growth_delta(self):
        # 10 L × 2·2¹²⁸ роста = 20 единиц токена, плюс уже начисленное
        amount0, amount1 = cl.uncollected(10, 2 * Q128, 0, 3, Q128, Q128, 7)
        self.assertEqual(amount0, 23)
        self.assertEqual(amount1, 7)

    def test_growth_goes_backwards_after_collect(self):
        """После сбора feeGrowthInsideLast становится больше «внутреннего» — разница
        считается по модулю 2²⁵⁶ и не должна улетать в астрономические числа."""
        amount0, _ = cl.uncollected(1, 100, 150, 0, 0, 0, 0)
        self.assertLess(amount0, Q128)


class DecodeTest(unittest.TestCase):
    def test_decode_position_layout(self):
        raw = "0x" + "".join([
            word(1), word(int("aa" * 20, 16)),
            word(int("bb" * 20, 16)), word(int("cc" * 20, 16)),
            word(3000), word(-208320 & ((1 << 256) - 1)), word(-201360 & ((1 << 256) - 1)),
            word(331328423456), word(111), word(222), word(333), word(444),
        ])
        pos = cl.decode_position(raw)
        self.assertEqual(pos["tier"], 3000)
        self.assertEqual(pos["tick_lower"], -208320)
        self.assertEqual(pos["tick_upper"], -201360)
        self.assertEqual(pos["liquidity"], 331328423456)
        self.assertEqual(pos["tokens_owed1"], 444)
        self.assertTrue(pos["token0"].endswith("bb" * 20))

    def test_decode_slot0_negative_tick(self):
        raw = "0x" + word(1 << 96) + word((1 << 256) - 203883)
        slot0 = cl.decode_slot0(raw)
        self.assertEqual(slot0["tick"], -203883)

    def test_price_in_quote_matches_known_eth_level(self):
        # тик −203 883 при 18/6 даёт ~1 400 долларов за ETH — это тот уровень, что
        # читается в живом пуле, и проверка ловит путаницу со знаками и decimals
        self.assertAlmostEqual(cl.price_in_quote(-203883, 18, 6), 1400, delta=12)


class OpenedAnchorTest(unittest.TestCase):
    def test_read_claimed_from_anchor_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cl_positions.json"
            path.write_text(json.dumps({"base:1": {"claimed_usd": "12.5"}}), encoding="utf-8")
            with mock.patch.object(cl, "OPENED_PATH", path):
                venue = {"chain": "base"}
                self.assertAlmostEqual(cl.read_claimed(venue, 1), 12.5)
                self.assertEqual(cl.read_claimed(venue, 2), 0.0)
                self.assertEqual(cl.opened_at(venue, 9), None)

    def test_first_seen_map_takes_earliest_record(self):
        records = [{"key": "base:1", "read_at": "2026-12-16T09:00:00+00:00"},
                   {"key": "base:1", "read_at": "2026-12-17T09:00:00+00:00"},
                   {"key": "arbitrum:2", "read_at": "2026-12-16T09:00:00+00:00"}]
        out = cl.first_seen_map(records)
        self.assertEqual(out["base:1"], "2026-12-16T09:00:00+00:00")
        self.assertEqual(len(out), 2)


STATE = {
    "token_id": 5, "venue": "Uniswap v3", "chain": "arbitrum", "chain_id": 42161,
    "pool": "0xpool", "tier_value": 3000, "tier_arg": "fee",
    "symbol0": "WETH", "symbol1": "USDC", "decimals0": 18, "decimals1": 6,
    "tick": -203883, "tick_lower": -208320, "tick_upper": -201360,
    "in_range": True, "ticks_to_lower": 4437, "ticks_to_upper": 2523,
    "amount0": 0.001068, "amount1": 2.4398, "capital_usd": 3.93,
    "price_quote": 1393.31, "unclaimed_usd": 0.000142, "unclaimed0": 1000,
    "unclaimed1": 3, "pool_liquidity": 485000000000000000,
    "share_of_active_pct": 0.000683, "liquidity": 331328423456, "closed": False,
}


class BuildRowTest(unittest.TestCase):
    def test_row_shape_and_apr(self):
        venue = {"venue": "Uniswap v3", "chain": "arbitrum", "chain_id": 42161}
        now = int(datetime.fromisoformat("2026-12-16T06:24:32+00:00").timestamp())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cl_positions.json"
            path.write_text(json.dumps({"arbitrum:5": {"opened_at": "2026-12-15T06:15:03+00:00"}}),
                            encoding="utf-8")
            with mock.patch.object(cl, "OPENED_PATH", path), \
                 mock.patch.object(cl, "read_position", return_value=dict(STATE)):
                row = cl.build_row(venue, 5, now=now)
        self.assertEqual(row["pair"], "WETH/USDC")
        self.assertEqual(row["status"], "в диапазоне")
        self.assertEqual(row["key"], "arbitrum:5")
        self.assertAlmostEqual(row["fees_usd"], 0.000142)
        # возраст считается от времени минта, а не от «сейчас»
        opened = datetime.fromisoformat("2026-12-15T06:15:03+00:00")
        days = (now - int(opened.timestamp())) / 86400.0
        self.assertAlmostEqual(row["days"], days, places=6)
        self.assertAlmostEqual(row["apr_pct"], 0.000142 / 3.93 * 365 / days * 100, places=6)

    def test_closed_position_returns_stub(self):
        venue = {"venue": "Uniswap v3", "chain": "arbitrum", "chain_id": 42161}
        with mock.patch.object(cl, "read_position", return_value={"closed": True,
                                                                 "venue": "Uniswap v3",
                                                                 "chain": "arbitrum"}):
            row = cl.build_row(venue, 7, now=0)
        self.assertTrue(row["closed"])
        self.assertEqual(row["pair"], "")

    def test_unknown_anchor_leaves_age_empty(self):
        venue = {"venue": "Uniswap v3", "chain": "arbitrum", "chain_id": 42161}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "none.json"
            with mock.patch.object(cl, "OPENED_PATH", path), \
                 mock.patch.object(cl, "read_position", return_value=dict(STATE)):
                row = cl.build_row(venue, 5, now=1)
        self.assertIsNone(row["days"])
        self.assertIsNone(row["apr_pct"])


class PortfolioTest(unittest.TestCase):
    def test_closed_and_foreign_pairs_are_filtered(self):
        venue = {"venue": "Uniswap v3", "chain": "arbitrum", "chain_id": 42161}
        rows = [
            {"closed": True, "base_symbol": "", "pair": ""},
            {"closed": False, "base_symbol": "USDC", "pair": "USDC/WETH"},
            {"closed": False, "base_symbol": "WETH", "pair": "WETH/USDC"},
        ]
        with mock.patch.object(cl, "VENUES", (venue,)), \
             mock.patch.object(cl, "owned_token_ids", return_value=[1, 2, 3]), \
             mock.patch.object(cl, "build_row", side_effect=rows):
            out = cl.portfolio(["0xabc"])
        self.assertEqual([r["pair"] for r in out["live"]], ["WETH/USDC"])

    def test_one_bad_position_does_not_kill_the_list(self):
        venue = {"venue": "Aerodrome Slipstream", "chain": "base", "chain_id": 8453}
        good = {"closed": False, "base_symbol": "WETH", "pair": "WETH/USDC"}
        with mock.patch.object(cl, "VENUES", (venue,)), \
             mock.patch.object(cl, "owned_token_ids", return_value=[1, 2]), \
             mock.patch.object(cl, "build_row", side_effect=[RuntimeError("RPC молчит"), good]):
            out = cl.portfolio(["0xabc"])
        self.assertEqual(len(out["live"]), 1)
        self.assertIn("RPC молчит", out["reason"])


if __name__ == "__main__":
    unittest.main()
