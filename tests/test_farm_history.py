"""Тесты истории доходности фарма."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import farm_history


def record(day: str, apr: float, pair: str = "ETH/USDG", range_id: str = "0xaa") -> dict:
    return {"date": day, "pair": pair, "range_id": range_id, "apr_pct": apr,
            "capital_usd": 260.0, "fees_usd": 0.06}


class LoadSaveTest(unittest.TestCase):
    def test_missing_file_gives_empty_list(self):
        with mock.patch.object(farm_history, "PATH", Path(tempfile.gettempdir()) / "нет-такого.json"):
            self.assertEqual(farm_history.load(), [])

    def test_broken_json_gives_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "farm_history.json"
            path.write_text("{это не json", encoding="utf-8")
            with mock.patch.object(farm_history, "PATH", path):
                self.assertEqual(farm_history.load(), [])

    def test_save_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "farm_history.json"
            with mock.patch.object(farm_history, "PATH", path):
                farm_history.save([record("2026-12-13", 9.7)])
                rows = farm_history.load()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["date"], "2026-12-13")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))[0]["apr_pct"], 9.7)

    def test_keep_limit_trims_oldest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "farm_history.json"
            with mock.patch.object(farm_history, "PATH", path), \
                 mock.patch.object(farm_history, "KEEP", 3):
                farm_history.save([record(f"2026-12-{d:02d}", d) for d in range(1, 6)])
                rows = farm_history.load()
            self.assertEqual(len(rows), 3)
            self.assertEqual([r["date"] for r in rows],
                             ["2026-12-03", "2026-12-04", "2026-12-05"])


class AppendTest(unittest.TestCase):
    def test_same_day_and_range_replaces(self):
        rows = farm_history.append([record("2026-12-13", 9.0)], record("2026-12-13", 12.0))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["apr_pct"], 12.0)

    def test_other_range_is_a_separate_record(self):
        rows = farm_history.append([record("2026-12-13", 9.0)], record("2026-12-13", 60.0, range_id="0xbb"))
        self.assertEqual(len(rows), 2)

    def test_new_day_is_added_in_order(self):
        rows = farm_history.append([record("2026-12-13", 9.0)], record("2026-12-14", 11.0))
        self.assertEqual([r["date"] for r in rows], ["2026-12-13", "2026-12-14"])


class TrendTest(unittest.TestCase):
    def test_counts_and_mean(self):
        rows = [record("2026-12-13", 10.0), record("2026-12-14", 20.0),
                record("2026-12-13", 5.0, pair="PONS/USDG")]
        result = farm_history.trend(rows, "ETH/USDG")
        self.assertEqual(result["count"], 2)
        self.assertAlmostEqual(result["mean_apr"], 15.0)
        self.assertEqual(result["first"]["apr_pct"], 10.0)
        self.assertEqual(result["last"]["apr_pct"], 20.0)

    def test_records_without_apr_are_skipped(self):
        rows = [{"date": "2026-12-13", "pair": "ETH/USDG", "range_id": "0xaa", "apr_pct": None}]
        result = farm_history.trend(rows, "ETH/USDG")
        self.assertEqual(result["count"], 0)
        self.assertIsNone(result["mean_apr"])

    def test_unknown_pair_gives_empty(self):
        result = farm_history.trend([record("2026-12-13", 9.0)], "XXX/USDG")
        self.assertEqual(result["points"], [])
        self.assertIsNone(result["first"])


if __name__ == "__main__":
    unittest.main()
