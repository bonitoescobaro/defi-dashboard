"""Тесты LP-позиций, которые держит протокол (vfat → Aerodrome)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from src import amm


def position(*, pool="0xC9fbA11eFd440C8E99b8CF9F24b99559E12bD178", chain="base",
             usd=2.53, kind="deposit", name="Aero Farming: EURC/USDC Pool",
             protocol="Aero", symbol="USDC", module="farming"):
    """Позиция в форме ответа Zerion."""
    return {
        "type": "positions",
        "id": f"{pool}-{chain}-{kind}",
        "attributes": {
            "protocol": protocol,
            "protocol_module": module,
            "position_type": kind,
            "pool_address": pool,
            "name": name,
            "value": usd,
            "fungible_info": {"symbol": symbol},
        },
        "relationships": {"chain": {"data": {"id": chain}}},
    }


def pool_items(*, usd=5.12, pool="0xC9fbA11eFd440C8E99b8CF9F24b99559E12bD178",
               module="farming", reward=0.0001, chain="base"):
    """Позиция так, как её отдаёт Zerion: EURC, USDC и отдельно награда."""
    return [
        position(pool=pool, chain=chain, usd=usd * 0.49, symbol="EURC", module=module),
        position(pool=pool, chain=chain, usd=usd * 0.51, symbol="USDC", module=module),
        position(pool=pool, chain=chain, usd=reward, kind="reward", symbol="AERO", module=module),
    ]


class NameParsingTest(unittest.TestCase):
    def test_pair_from_zerion_name(self):
        self.assertEqual(amm._pair_from_name("Aero Farming: EURC/USDC Pool"), ("EURC", "USDC"))
        self.assertEqual(amm._pair_from_name("Uniswap V3: WETH/USDC"), ("WETH", "USDC"))
        self.assertEqual(amm._pair_from_name("Пул без пары"), ("", ""))

    def test_venue_keeps_the_aggregator_visible(self):
        self.assertEqual(amm._venue_of("Aero"), "Aerodrome (LP в протоколе)")
        self.assertEqual(amm._venue_of("Vfat"), "Vfat (LP в протоколе)")


class PositionsTest(unittest.TestCase):
    def run_with(self, items, anchors=None):
        with mock.patch.object(amm.zerion, "_call", return_value={"data": items}):
            return amm.positions(["0xabc"], anchors=anchors or {})

    def test_two_legs_become_one_row(self):
        """EURC и USDC — две записи Zerion, но это одна позиция."""
        result = self.run_with(pool_items())
        self.assertEqual(len(result["live"]), 1)
        row = result["live"][0]
        self.assertAlmostEqual(row["capital_usd"], 5.12, places=6)
        self.assertAlmostEqual(row["unclaimed_usd"], 0.0001, places=6)
        self.assertEqual(row["pair"], "EURC/USDC")
        self.assertEqual(row["kind"], "amm")
        self.assertEqual(row["status"], "полный диапазон")
        self.assertTrue(row["in_range"])
        self.assertEqual(row["venue"], "Aerodrome (LP в протоколе)")

    def test_item_without_pool_address_is_not_a_pool_position(self):
        bad = position()
        bad["attributes"].pop("pool_address")
        self.assertEqual(self.run_with([bad])["live"], [])

    def test_dust_is_dropped(self):
        self.assertEqual(self.run_with(pool_items(usd=0.01))["live"], [])

    def test_lending_is_not_a_pool(self):
        """Aave и подобные приходят с тем же pool_address, но это не LP."""
        items = pool_items(module="lending")
        self.assertEqual(self.run_with(items)["live"], [])

    def test_single_token_vault_is_not_a_pool(self):
        """Один токен на входе — вклад, а не пул (AERO Pool, Convex)."""
        self.assertEqual(self.run_with([position(usd=397.0, module="locked")])["live"], [])

    def test_pool_already_read_from_contract_is_skipped(self):
        """Ту же позицию не считаем дважды: NFT уже прочитан контрактом."""
        with mock.patch.object(amm.zerion, "_call", return_value={"data": pool_items()}):
            result = amm.positions(["0xabc"], anchors={},
                                   known_pools=("0xc9fba11efd440c8e99b8cf9f24b99559e12bd178",))
        self.assertEqual(result["live"], [])

    def test_two_pools_stay_two_rows(self):
        result = self.run_with(
            pool_items(usd=5.0)
            + pool_items(usd=7.0, pool="0xdeadbeef00000000000000000000000000000001"))
        self.assertEqual(len(result["live"]), 2)

    def test_indexer_failure_is_a_reason_not_a_crash(self):
        with mock.patch.object(amm.zerion, "_call", side_effect=RuntimeError("нет сети")):
            result = amm.positions(["0xabc"], anchors={})
        self.assertEqual(result["live"], [])
        self.assertIn("нет сети", result["reason"])


class GrowthTest(unittest.TestCase):
    def test_no_anchor_means_no_fees(self):
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(usd=5.0)}):
            row = amm.positions(["0xabc"], anchors={})["live"][0]
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIsNone(row["apr_pct"])

    def test_growth_since_anchor_is_the_income(self):
        key = "base:pool:0xc9fba11efd440c8e99b8cf9f24b99559e12bd178"
        anchors = {key: {"seen_at": "2026-12-20T09:00:00+00:00", "value_usd": 4.9}}
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(usd=5.0)}):
            row = amm.positions(["0xabc"], anchors=anchors)["live"][0]
        self.assertAlmostEqual(row["fees_usd"], 0.1, places=6)
        self.assertGreater(row["days"], 0)
        self.assertIsNotNone(row["apr_pct"])

    def test_value_drop_is_not_negative_income(self):
        key = "base:pool:0xc9fba11efd440c8e99b8cf9f24b99559e12bd178"
        anchors = {key: {"seen_at": "2026-12-20T09:00:00+00:00", "value_usd": 9.0}}
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(usd=5.0)}):
            row = amm.positions(["0xabc"], anchors=anchors)["live"][0]
        self.assertEqual(row["fees_usd"], 0.0)


class DepositJumpTest(unittest.TestCase):
    """Донесённые деньги — не доход, даже если вклад вырос в разы."""

    KEY = "base:pool:0xc9fba11efd440c8e99b8cf9f24b99559e12bd178"

    def run_with_anchor(self, value: float, capital: float = 5.12):
        anchors = {self.KEY: {"seen_at": "2026-12-20T09:00:00+00:00", "value_usd": value}}
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(usd=capital)}):
            return amm.positions(["0xabc"], anchors=anchors)["live"][0]

    def test_big_jump_is_a_deposit_not_income(self):
        row = self.run_with_anchor(5.0, capital=265.0)
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIsNone(row["apr_pct"])
        self.assertIn("перенесён", row["note"])
        self.assertAlmostEqual(row["re_anchor_usd"], 265.0, places=4)

    def test_small_growth_is_still_income(self):
        row = self.run_with_anchor(5.0, capital=5.02)
        self.assertAlmostEqual(row["fees_usd"], 0.02, places=6)
        self.assertNotIn("re_anchor_usd", row)

    def test_withdrawal_is_not_negative_income(self):
        row = self.run_with_anchor(5.0, capital=1.0)
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIn("перенесён", row["note"])

    def test_fresh_anchor_does_not_annualize_a_short_interval(self):
        """Возраст меньше суток — годовая доходность не показывается вовсе.

        Иначе один цент комиссий на свежем якоре превращается в «177% годовых».
        """
        stamp = amm.datetime.now(amm.timezone.utc).isoformat(timespec="seconds")
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(usd=5.0)}):
            fresh = amm.positions(
                ["0xabc"],
                anchors={self.KEY: {"seen_at": stamp, "value_usd": 4.99}},
            )["live"][0]
        self.assertLess(fresh["days"], 1.0)
        self.assertGreater(fresh["fees_usd"], 0)
        self.assertIsNone(fresh["apr_pct"])

    def test_anchor_older_than_a_day_gives_an_apr(self):
        row = self.run_with_anchor(5.0, capital=5.02)
        self.assertIsNotNone(row["apr_pct"])

    def test_anchor_moves_to_the_new_amount(self):
        """Иначе следующий замер снова посчитает депозит доходом."""
        row = self.run_with_anchor(5.0, capital=265.0)
        moved = amm.refresh_anchors([row], {})
        self.assertAlmostEqual(moved[self.KEY]["value_usd"], 265.0, places=4)


class AnchorTest(unittest.TestCase):
    def test_anchor_is_set_once_and_never_overwritten(self):
        row = {"key": "base:pool:0xaa", "capital_usd": 5.0}
        first = amm.refresh_anchors([row], {})
        self.assertIn("base:pool:0xaa", first)
        seen_at = first["base:pool:0xaa"]["seen_at"]
        second = amm.refresh_anchors([{"key": "base:pool:0xaa", "capital_usd": 6.0}], first)
        self.assertEqual(second["base:pool:0xaa"]["seen_at"], seen_at)
        self.assertEqual(second["base:pool:0xaa"]["value_usd"], 5.0)

    def test_anchors_round_trip(self):
        saved = amm.ANCHORS
        try:
            amm.ANCHORS = Path(saved).parent / ".tmp_amm_anchors.json"
            amm.save_anchors({"base:pool:0xaa": {"seen_at": "2026-12-21T09:00:00+00:00",
                                                 "value_usd": 5.0}})
            self.assertAlmostEqual(amm.load_anchors()["base:pool:0xaa"]["value_usd"], 5.0)
        finally:
            Path(amm.ANCHORS).unlink(missing_ok=True)
            amm.ANCHORS = saved

    def test_missing_file_gives_empty(self):
        saved = amm.ANCHORS
        try:
            amm.ANCHORS = Path(saved).parent / ".tmp_amm_missing.json"
            self.assertEqual(amm.load_anchors(), {})
        finally:
            amm.ANCHORS = saved


if __name__ == "__main__":
    unittest.main()