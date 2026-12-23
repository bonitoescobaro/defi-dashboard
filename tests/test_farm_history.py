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


class VenueFilterTest(unittest.TestCase):
    """Только площадки, где реально стоит капитал."""

    def test_fables_counts_as_its_own_venue(self):
        self.assertEqual(farm_history.venue_of({"pair": "ETH/USDG"}), "Fables")
        self.assertEqual(farm_history.venue_of({"venue": "Aerodrome Slipstream"}), "Aerodrome Slipstream")

    def test_prefix_and_case_do_not_matter(self):
        position = {"venue": "aerodrome slipstream", "pair": "WETH/USDC"}
        self.assertTrue(farm_history.keep_venue(position, ("Aerodrome Slipstream",)))

    def test_last_closed_venues_are_dropped(self):
        positions = [
            {"venue": "Aerodrome Slipstream", "pair": "WETH/USDC"},
            {"venue": "Uniswap v3", "pair": "WETH/USDC"},
            {"pair": "ETH/USDG"},   # Fables
        ]
        kept = farm_history.active_positions(positions, ("Aerodrome Slipstream",))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["venue"], "Aerodrome Slipstream")

    def test_empty_list_keeps_everything(self):
        positions = [{"venue": "Uniswap v3"}, {"pair": "ETH/USDG"}]
        self.assertEqual(len(farm_history.active_positions(positions)), 2)
        self.assertEqual(len(farm_history.active_positions(positions, ())), 2)


class ContractPoolsTest(unittest.TestCase):
    """Список пулов, уже прочитанных из контракта: без него позиция двоится."""

    def test_pool_and_range_id_both_count(self):
        pools = farm_history.pools_read_from_contract([
            {"pool": "0x4A7AF46BC8ABC00048C6C7920A1488DAF568366C"},
            {"range_id": "1147626"},
            {},
        ])
        self.assertEqual(pools, ("0x4a7af46bc8abc00048c6c7920a1488daf568366c", "1147626"))

    def test_empty_positions_give_empty(self):
        self.assertEqual(farm_history.pools_read_from_contract([]), ())


class DailyFeesTest(unittest.TestCase):
    """Комиссии за сутки — разница между замерами, а не накопленный итог."""

    @staticmethod
    def measure(day: str, fees: float, *, key: str = "base:1", label: str = "Aerodrome",
                capital: float = 5.0, read_at: str | None = None) -> dict:
        return {"date": day, "key": key, "label": label, "fees_usd": fees,
                "capital_usd": capital, "read_at": read_at or f"{day}T09:00:00+03:00"}

    def test_difference_between_measurements(self):
        rows = farm_history.daily_fees([
            self.measure("2026-12-20", 0.0200),
            self.measure("2026-12-21", 0.0304),
        ])
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0]["per_day"], 0.0104, places=6)
        self.assertAlmostEqual(rows[0]["days"], 1.0, places=3)
        self.assertEqual(rows[0]["date"], "2026-12-21")

    def test_missed_day_is_divided_by_the_interval(self):
        """Задача не отработала день — заработок не удваивается, а делится."""
        rows = farm_history.daily_fees([
            self.measure("2026-12-18", 0.0),
            self.measure("2026-12-21", 0.0300),
        ])
        self.assertAlmostEqual(rows[0]["days"], 3.0, places=3)
        self.assertAlmostEqual(rows[0]["per_day"], 0.01, places=6)

    def test_negative_difference_is_skipped(self):
        """Сбор комиссий не делает заработок отрицательным."""
        rows = farm_history.daily_fees([
            self.measure("2026-12-20", 0.5),
            self.measure("2026-12-21", 0.1),
        ])
        self.assertEqual(rows, [])

    def test_positions_do_not_mix(self):
        rows = farm_history.daily_fees([
            self.measure("2026-12-20", 0.0, key="base:1", label="Aero"),
            self.measure("2026-12-21", 0.01, key="base:1", label="Aero"),
            self.measure("2026-12-20", 1.0, key="robinhood:2", label="Fables"),
            self.measure("2026-12-21", 1.2, key="robinhood:2", label="Fables"),
        ])
        self.assertEqual({r["label"] for r in rows}, {"Aero", "Fables"})
        aero = [r for r in rows if r["label"] == "Aero"][0]
        fables = [r for r in rows if r["label"] == "Fables"][0]
        self.assertAlmostEqual(aero["per_day"], 0.01, places=6)
        self.assertAlmostEqual(fables["per_day"], 0.2, places=6)

    def test_venue_filter_applies_to_records(self):
        records = [
            {"date": "2026-12-20", "venue": "Fables", "fees_usd": 1.0, "key": "robinhood:1"},
            {"date": "2026-12-21", "venue": "Fables", "fees_usd": 1.2, "key": "robinhood:1"},
            {"date": "2026-12-20", "venue": "Aerodrome Slipstream", "fees_usd": 0.0, "key": "base:1"},
            {"date": "2026-12-21", "venue": "Aerodrome Slipstream", "fees_usd": 0.01, "key": "base:1"},
        ]
        rows = farm_history.daily_fees(records, ("Aerodrome Slipstream",))
        self.assertEqual([r["label"] for r in rows], ["позиция"])  # метки в записях нет
        self.assertAlmostEqual(rows[0]["per_day"], 0.01, places=6)

    def test_since_skips_earlier_measurements(self):
        """Период до переноса денег в пул в статистику не идёт."""
        rows = farm_history.daily_fees([
            self.measure("2026-12-19", 0.0200),
            self.measure("2026-12-20", 0.0304),
            self.measure("2026-12-22", 0.3500),
            self.measure("2026-12-23", 0.6612),
        ], since="2026-12-22")
        self.assertEqual([r["date"] for r in rows], ["2026-12-22", "2026-12-23"])
        self.assertAlmostEqual(rows[0]["per_day"], 0.1598, places=6)

    def test_measurement_before_the_period_is_still_the_baseline(self):
        """Первый день периода должен получить столбик, а не пропуск."""
        rows = farm_history.daily_fees([
            self.measure("2026-12-21", 0.0100),
            self.measure("2026-12-22", 0.0200),
        ], since="2026-12-22")
        self.assertEqual([r["date"] for r in rows], ["2026-12-22"])
        self.assertAlmostEqual(rows[0]["per_day"], 0.0100, places=6)

    def test_lone_measurement_inside_the_period_gives_nothing(self):
        """Одного замера мало для разницы — предыдущего просто нет."""
        rows = farm_history.daily_fees([self.measure("2026-12-23", 0.66)],
                                       since="2026-12-22")
        self.assertEqual(rows, [])

    def test_summary_counts_days_capital_and_apr(self):
        rows = farm_history.daily_fees([
            self.measure("2026-12-20", 0.0, capital=100.0),
            self.measure("2026-12-21", 0.01, capital=100.0),
            self.measure("2026-12-22", 0.03, capital=100.0),
        ])
        summary = farm_history.fee_summary(rows)
        self.assertEqual(len(summary), 1)
        self.assertAlmostEqual(summary[0]["per_day"], 0.015, places=6)
        self.assertAlmostEqual(summary[0]["fees"], 0.03, places=6)
        self.assertAlmostEqual(summary[0]["apr_pct"], 0.015 * 365 / 100 * 100, places=4)


if __name__ == "__main__":
    unittest.main()
