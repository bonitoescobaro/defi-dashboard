"""Тесты LP-позиций, которые держит протокол (vfat → Aerodrome)."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from src import amm

KEY = "base:pool:0xc9fba11efd440c8e99b8cf9f24b99559e12bd178"
POOL = "0xC9fbA11eFd440C8E99b8CF9F24b99559E12bD178"


def position(*, pool=POOL, chain="base", usd=2.53, kind="deposit",
             name="Aero Farming: EURC/USDC Pool", protocol="Aero", symbol="USDC",
             module="farming", qty=None):
    """Позиция в форме ответа Zerion: со стоимостью и количеством токенов."""
    attributes = {
        "protocol": protocol,
        "protocol_module": module,
        "position_type": kind,
        "pool_address": pool,
        "name": name,
        "value": usd,
        "fungible_info": {"symbol": symbol},
    }
    if qty is not None:
        attributes["quantity"] = {"float": qty, "decimals": 18, "int": str(int(qty * 10**18))}
    return {
        "type": "positions",
        "id": f"{pool}-{chain}-{kind}-{symbol}",
        "attributes": attributes,
        "relationships": {"chain": {"data": {"id": chain}}},
    }


def pool_items(*, eurc_qty=2.40, usdc_qty=2.60, eurc_price=1.07, pool=POOL,
               module="farming", chain="base", reward=0.0001):
    """Позиция так, как её отдаёт Zerion: две ноги плюс отдельно награда."""
    return [
        position(pool=pool, chain=chain, symbol="EURC", module=module,
                 qty=eurc_qty, usd=eurc_qty * eurc_price),
        position(pool=pool, chain=chain, symbol="USDC", module=module,
                 qty=usdc_qty, usd=usdc_qty),
        position(pool=pool, chain=chain, symbol="AERO", module=module,
                 kind="reward", qty=0.0002, usd=reward),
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
    def run_with(self, items, anchors=None, **kwargs):
        with mock.patch.object(amm.zerion, "_call", return_value={"data": items}):
            return amm.positions(["0xabc"], anchors=anchors if anchors is not None else {},
                                 **kwargs)

    def test_two_legs_become_one_row(self):
        """EURC и USDC — две записи Zerion, но это одна позиция."""
        result = self.run_with(pool_items())
        self.assertEqual(len(result["live"]), 1)
        row = result["live"][0]
        self.assertAlmostEqual(row["capital_usd"], 2.40 * 1.07 + 2.60, places=6)
        self.assertAlmostEqual(row["unclaimed_usd"], 0.0001, places=6)
        self.assertEqual(row["pair"], "EURC/USDC")
        self.assertEqual(row["kind"], "amm")
        self.assertEqual(row["status"], "полный диапазон")
        self.assertTrue(row["in_range"])
        self.assertEqual(row["venue"], "Aerodrome (LP в протоколе)")
        self.assertAlmostEqual(row["legs"]["EURC"], 2.40, places=6)

    def test_item_without_pool_address_is_not_a_pool_position(self):
        bad = position()
        bad["attributes"].pop("pool_address")
        self.assertEqual(self.run_with([bad])["live"], [])

    def test_dust_is_dropped(self):
        self.assertEqual(self.run_with(pool_items(eurc_qty=0.004, usdc_qty=0.005))["live"], [])

    def test_lending_is_not_a_pool(self):
        """Aave и подобные приходят с тем же pool_address, но это не LP."""
        self.assertEqual(self.run_with(pool_items(module="lending"))["live"], [])

    def test_single_token_vault_is_not_a_pool(self):
        """Один токен на входе — вклад, а не пул (AERO Pool, Convex)."""
        self.assertEqual(self.run_with([position(usd=397.0, module="locked")])["live"], [])

    def test_pool_already_read_from_contract_is_skipped(self):
        """Ту же позицию не считаем дважды: NFT уже прочитан контрактом."""
        result = self.run_with(pool_items(), known_pools=(POOL.lower(),))
        self.assertEqual(result["live"], [])

    def test_two_pools_stay_two_rows(self):
        result = self.run_with(pool_items()
                               + pool_items(pool="0xdeadbeef00000000000000000000000000000001"))
        self.assertEqual(len(result["live"]), 2)

    def test_indexer_failure_is_a_reason_not_a_crash(self):
        with mock.patch.object(amm.zerion, "_call", side_effect=RuntimeError("нет сети")):
            result = amm.positions(["0xabc"], anchors={})
        self.assertEqual(result["live"], [])
        self.assertIn("нет сети", result["reason"])


class IncomeTest(unittest.TestCase):
    """Доход — прибавка токенов, а не прирост стоимости: курс валюты не мешает."""

    def run_with(self, anchors, **kwargs):
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(**kwargs)}):
            return amm.positions(["0xabc"], anchors=anchors)["live"][0]

    def test_no_anchor_means_no_fees(self):
        row = self.run_with({})
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIsNone(row["apr_pct"])
        self.assertIn("перенесён", row["note"])

    def test_income_is_the_added_tokens(self):
        anchors = {KEY: {"seen_at": "2026-12-20T09:00:00+00:00",
                         "legs": {"EURC": 2.39, "USDC": 2.600}}}
        row = self.run_with(anchors, eurc_qty=2.40, usdc_qty=2.605)
        self.assertAlmostEqual(row["fees_usd"], 0.01 * 1.07 + 0.005, places=6)
        self.assertIsNotNone(row["apr_pct"])

    def test_currency_drop_no_longer_hides_the_fees(self):
        """EURC подешевел, но токенов прибавилось — доход всё равно виден.

        Это и был баг: считая стоимость вклада, падение курса съедало комиссии, и
        позиция показывала ноль, хотя пул платил.
        """
        anchors = {KEY: {"seen_at": "2026-12-22T09:00:00+00:00",
                         "legs": {"EURC": 2.400, "USDC": 2.600}}}
        row = self.run_with(anchors, eurc_qty=2.405, usdc_qty=2.603, eurc_price=1.0675)
        self.assertAlmostEqual(row["fees_usd"], 0.005 * 1.0675 + 0.003, places=6)
        self.assertLess(row["capital_usd"], 2.400 * 1.074 + 2.600)

    def test_tokens_unchanged_give_no_income(self):
        anchors = {KEY: {"seen_at": "2026-12-22T09:00:00+00:00",
                         "legs": {"EURC": 2.40, "USDC": 2.60}}}
        row = self.run_with(anchors, eurc_qty=2.40, usdc_qty=2.60)
        self.assertEqual(row["fees_usd"], 0.0)


class DepositJumpTest(unittest.TestCase):
    """Донесённые деньги — не доход, даже если вклад вырос в разы."""

    ANCHOR = {"seen_at": "2026-12-20T09:00:00+00:00", "legs": {"EURC": 2.4, "USDC": 2.6}}

    def run_with_anchor(self, **kwargs):
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items(**kwargs)}):
            return amm.positions(["0xabc"], anchors={KEY: dict(self.ANCHOR)})["live"][0]

    def test_big_top_up_is_a_deposit_not_income(self):
        row = self.run_with_anchor(eurc_qty=120.0, usdc_qty=130.0)
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIsNone(row["apr_pct"])
        self.assertIn("перенесён", row["note"])
        self.assertGreater(row["re_anchor_usd"], 200)

    def test_small_growth_is_still_income(self):
        row = self.run_with_anchor(eurc_qty=2.41, usdc_qty=2.605)
        self.assertGreater(row["fees_usd"], 0)
        self.assertNotIn("re_anchor_usd", row)

    def test_withdrawal_is_not_negative_income(self):
        row = self.run_with_anchor(eurc_qty=0.5, usdc_qty=0.55)
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIn("перенесён", row["note"])

    def test_new_leg_counts_as_a_deposit(self):
        """Нога, которой на якоре не было, — это внос, а не доход."""
        items = pool_items() + [position(symbol="USDT", qty=5.0, usd=5.0)]
        with mock.patch.object(amm.zerion, "_call", return_value={"data": items}):
            row = amm.positions(["0xabc"], anchors={KEY: dict(self.ANCHOR)})["live"][0]
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIn("перенесён", row["note"])

    def test_old_style_anchor_restarts_the_count(self):
        """Якорь с суммой и без количеств: способ счёта сменился, отсчёт заново."""
        anchors = {KEY: {"seen_at": "2026-12-20T09:00:00+00:00", "value_usd": 4.9}}
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items()}):
            row = amm.positions(["0xabc"], anchors=anchors)["live"][0]
        self.assertEqual(row["fees_usd"], 0.0)
        self.assertIn("перенесён", row["note"])

    def test_fresh_anchor_does_not_annualize_a_short_interval(self):
        """Возраст меньше суток — годовой доход не показываем вовсе."""
        stamp = amm.datetime.now(amm.timezone.utc).isoformat(timespec="seconds")
        anchors = {KEY: {"seen_at": stamp, "legs": {"EURC": 2.399, "USDC": 2.6}}}
        with mock.patch.object(amm.zerion, "_call",
                               return_value={"data": pool_items()}):
            fresh = amm.positions(["0xabc"], anchors=anchors)["live"][0]
        self.assertLess(fresh["days"], 1.0)
        self.assertGreater(fresh["fees_usd"], 0)
        self.assertIsNone(fresh["apr_pct"])

    def test_anchor_older_than_a_day_gives_an_apr(self):
        row = self.run_with_anchor(eurc_qty=2.41, usdc_qty=2.605)
        self.assertIsNotNone(row["apr_pct"])


class AnchorTest(unittest.TestCase):
    def test_anchor_keeps_quantities_and_is_not_overwritten(self):
        row = {"key": "base:pool:0xaa", "capital_usd": 5.0, "legs": {"EURC": 2.4, "USDC": 2.6}}
        first = amm.refresh_anchors([row], {})
        self.assertAlmostEqual(first["base:pool:0xaa"]["legs"]["EURC"], 2.4, places=6)
        seen_at = first["base:pool:0xaa"]["seen_at"]
        second = amm.refresh_anchors(
            [{"key": "base:pool:0xaa", "capital_usd": 6.0, "legs": {"EURC": 9.9}}], first)
        self.assertEqual(second["base:pool:0xaa"]["seen_at"], seen_at)
        self.assertAlmostEqual(second["base:pool:0xaa"]["legs"]["EURC"], 2.4, places=6)

    def test_deposit_moves_the_anchor(self):
        """Иначе следующий замер снова посчитает внос доходом."""
        row = {"key": "base:pool:0xaa", "capital_usd": 265.0, "re_anchor_usd": 265.0,
               "legs": {"EURC": 120.0, "USDC": 130.0}}
        moved = amm.refresh_anchors([row], {})
        self.assertAlmostEqual(moved["base:pool:0xaa"]["legs"]["EURC"], 120.0, places=4)

    def test_anchor_in_the_old_format_is_rewritten(self):
        old = {"base:pool:0xaa": {"seen_at": "2026-12-20T09:00:00+00:00", "value_usd": 5.0}}
        fixed = amm.refresh_anchors(
            [{"key": "base:pool:0xaa", "capital_usd": 5.0, "legs": {"EURC": 2.4}}], old)
        self.assertIn("legs", fixed["base:pool:0xaa"])
        self.assertNotIn("value_usd", fixed["base:pool:0xaa"])

    def test_anchors_round_trip(self):
        saved = amm.ANCHORS
        try:
            amm.ANCHORS = Path(saved).parent / ".tmp_amm_anchors.json"
            amm.save_anchors({"base:pool:0xaa": {"seen_at": "2026-12-21T09:00:00+00:00",
                                                 "legs": {"EURC": 2.4}}})
            self.assertAlmostEqual(amm.load_anchors()["base:pool:0xaa"]["legs"]["EURC"], 2.4)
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
