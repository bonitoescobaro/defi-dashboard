"""Тесты ключевых точек: расчёт лестниц, срабатывание, переход к следующей."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import levels

CONFIG = {
    "check_every_min": 30,
    "ladders": (
        {"id": "dca-eth", "title": "DCA ETH", "source": "DCA", "asset": "ETH",
         "note": "докупка на просадке", "base": 1690.0, "drops": (30, 40, 50)},
        {"id": "gm-btc", "title": "GM BTC", "source": "GM", "asset": "BTC",
         "note": "сокращение риска", "base": 66726.0, "drops": (40, 50)},
    ),
}


class LaddersTest(unittest.TestCase):
    def test_points_from_base_and_drops(self):
        rows = levels.ladders(CONFIG)
        first = rows[0]
        self.assertEqual(first["asset"], "ETH")
        self.assertEqual([round(p) for p in first["points"]], [1183, 1014, 845])

    def test_explicit_points_are_respected(self):
        config = {"ladders": ({"id": "x", "title": "X", "points": (10.0, 5.0)},)}
        self.assertEqual(levels.ladders(config)[0]["points"], [10.0, 5.0])

    def test_default_points_have_ids_and_waiting_status(self):
        points = levels.default_points(CONFIG)
        self.assertEqual(len(points), 5)
        self.assertEqual(points[0]["id"], "dca-eth-1")
        self.assertEqual(points[0]["ladder"], "dca-eth")
        self.assertEqual(points[0]["step"], 1)
        self.assertTrue(all(p["status"] == "ждём" for p in points))


class CheckTest(unittest.TestCase):
    def test_price_above_point_does_not_fire(self):
        points = levels.default_points(CONFIG)
        _, fired = levels.check({"ETH": 1370.0, "BTC": 44000.0}, points)
        self.assertEqual(fired, [])
        self.assertTrue(all(p["status"] == "ждём" for p in points))

    def test_price_at_point_fires(self):
        points = levels.default_points(CONFIG)
        _, fired = levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        self.assertEqual([p["id"] for p in fired], ["dca-eth-1"])
        self.assertEqual(points[0]["status"], "сработала")
        self.assertEqual(points[0]["triggered_price"], 1183.0)

    def test_price_below_two_points_closes_both(self):
        points = levels.default_points(CONFIG)
        # лестница ETH: 1183, 1014, 845 — при 900 цена прошла первые две
        _, fired = levels.check({"ETH": 900.0, "BTC": 44000.0}, points)
        self.assertEqual([p["id"] for p in fired], ["dca-eth-1", "dca-eth-2"])

    def test_price_below_whole_ladder_closes_all(self):
        points = levels.default_points(CONFIG)
        _, fired = levels.check({"ETH": 800.0, "BTC": 44000.0}, points)
        self.assertEqual([p["id"] for p in fired],
                         ["dca-eth-1", "dca-eth-2", "dca-eth-3"])
        self.assertIsNone(levels.next_point(points, "dca-eth"))

    def test_second_ladder_is_independent(self):
        points = levels.default_points(CONFIG)
        _, fired = levels.check({"ETH": 1370.0, "BTC": 39000.0}, points)
        self.assertEqual([p["id"] for p in fired], ["gm-btc-1"])

    def test_missing_price_skips_ladder(self):
        points = levels.default_points(CONFIG)
        _, fired = levels.check({"ETH": 1370.0}, points)
        self.assertEqual(fired, [])

    def test_already_fired_point_does_not_fire_twice(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        _, fired = levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        self.assertEqual(fired, [])


class NextPointTest(unittest.TestCase):
    def test_next_is_lowest_step_still_waiting(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        nxt = levels.next_point(points, "dca-eth")
        assert nxt is not None
        self.assertEqual(nxt["step"], 2)

    def test_exhausted_ladder_gives_none(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 800.0, "BTC": 44000.0}, points)
        self.assertIsNone(levels.next_point(points, "dca-eth"))


class ViewTest(unittest.TestCase):
    def test_distance_and_counters(self):
        points = levels.default_points(CONFIG)
        rows = levels.view({"ETH": 1370.0, "BTC": 44000.0}, points)
        eth = next(r for r in rows if r["id"] == "dca-eth")
        self.assertEqual(eth["source"], "DCA")
        self.assertEqual(round(eth["target"]["price"]), 1183)
        self.assertAlmostEqual(eth["distance_pct"], (1370 - 1183) / 1370 * 100, places=6)
        self.assertEqual(eth["passed"], 0)
        self.assertEqual(eth["total"], 3)

    def test_passed_counter_grows(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 1100.0, "BTC": 44000.0}, points)
        rows = levels.view({"ETH": 1100.0, "BTC": 44000.0}, points)
        eth = next(r for r in rows if r["id"] == "dca-eth")
        self.assertEqual(eth["passed"], 1)
        self.assertEqual(round(eth["target"]["price"]), 1014)


class MergeTest(unittest.TestCase):
    def test_triggered_state_survives_and_new_points_appear(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        merged = levels.merge(points, CONFIG)
        self.assertEqual(merged[0]["status"], "сработала")
        self.assertIsNotNone(merged[0]["triggered_at"])
        self.assertEqual(merged[1]["status"], "ждём")

    def test_price_change_in_config_does_not_untouch_history(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        changed = {"ladders": ({"id": "dca-eth", "title": "DCA ETH", "asset": "ETH",
                                "base": 2000.0, "drops": (30,)},)}
        merged = levels.merge(points, changed)
        self.assertEqual(merged[0]["status"], "сработала")
        self.assertEqual(merged[0]["price"], 1183.0)  # цена, по которой сработало


class StateFileTest(unittest.TestCase):
    def test_roundtrip(self):
        points = levels.default_points(CONFIG)
        levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "levels.json"
            with mock.patch.object(levels, "PATH", path):
                levels.save(points)
                restored = levels.load()
                raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(restored), len(points))
        self.assertEqual(restored[0]["status"], "сработала")
        self.assertIn("updated_at", raw)

    def test_missing_and_broken_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "levels.json"
            with mock.patch.object(levels, "PATH", path):
                self.assertEqual(levels.load(), [])
                path.write_text("{не json", encoding="utf-8")
                self.assertEqual(levels.load(), [])


class MessageTest(unittest.TestCase):
    def test_message_lists_fired_points(self):
        points = levels.default_points(CONFIG)
        _, fired = levels.check({"ETH": 1183.0, "BTC": 44000.0}, points)
        text = levels.message(fired, {"ETH": 1183.0})
        self.assertIn("DCA ETH", text)
        self.assertIn("1,183", text)
        self.assertIn("сработала", text)

    def test_no_fired_points_gives_empty_message(self):
        self.assertEqual(levels.message([], {"ETH": 1400.0}), "")


if __name__ == "__main__":
    unittest.main()
