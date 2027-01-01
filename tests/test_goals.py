"""Тесты цели по портфелю: одна формула на дашборд и месячный отчёт."""

from __future__ import annotations

import datetime as dt
import unittest

from src import goals


class PortfolioProgressTest(unittest.TestCase):
    def test_half_way(self):
        p = goals.portfolio_progress(2950, goal=5900)
        self.assertAlmostEqual(p["share"], 50.0)
        self.assertAlmostEqual(p["remaining"], 2950.0)
        self.assertFalse(p["reached"])

    def test_above_goal_clamps_remaining_and_flags_reached(self):
        p = goals.portfolio_progress(6100, goal=5900)
        self.assertEqual(p["remaining"], 0.0)
        self.assertTrue(p["reached"])
        # доля может быть больше 100 — это и есть «пора поднимать планку»
        self.assertAlmostEqual(p["share"], 103.39, places=2)

    def test_exact_goal_is_reached(self):
        self.assertTrue(goals.portfolio_progress(5900, goal=5900)["reached"])

    def test_zero_goal_does_not_divide_by_zero(self):
        p = goals.portfolio_progress(1234, goal=0)
        self.assertEqual(p["share"], 0.0)
        self.assertFalse(p["reached"])

    def test_missing_total_is_zero_not_error(self):
        p = goals.portfolio_progress(None, goal=5900)
        self.assertEqual(p["current"], 0.0)
        self.assertEqual(p["share"], 0.0)

    def test_title_uses_configured_goal(self):
        """В заголовке — цель из config, а не число, вписанное в тест.

        Число здесь уже однажды разошлось с `PORTFOLIO_GOAL` и уронило прогон:
        цель поменяли на $10 000, а тест продолжал требовать $5 900.
        """
        from src.config import PORTFOLIO_GOAL

        title = goals.portfolio_progress(0)["title"]
        self.assertIn(goals.money_usd(PORTFOLIO_GOAL), title)
        self.assertIn("Портфель", title)


class MoneyTest(unittest.TestCase):
    def test_thousands_use_space(self):
        self.assertEqual(goals.money_usd(5043), "$5 043")
        self.assertEqual(goals.money_usd(5900.4), "$5 900")

    def test_under_thousand_has_no_separator(self):
        self.assertEqual(goals.money_usd(857), "$857")
        self.assertEqual(goals.money_usd(0), "$0")


class EtaTest(unittest.TestCase):
    """Срок до цели при взносе: 0% — пол, остальное — сценарии."""

    START = dt.date(2026, 12, 27)

    def eta(self, current, rates, monthly=200.0, goal=10000.0):
        return goals.portfolio_eta(current, goal=goal, monthly=monthly,
                                   rates=rates, start=self.START)

    def test_without_return_the_floor_is_twenty_eight_months(self):
        """$4 410 и $200/мес: 27 взносов мало, 28 хватает — апрель 2029."""
        row = self.eta(4410, (0.0,))[0]
        self.assertEqual(row["months"], 28)
        self.assertEqual(row["label"], "апрель 2029")
        self.assertAlmostEqual(row["value"], 10010.0)
        self.assertTrue(row["reached"])

    def test_market_shortens_but_does_not_cancel_the_floor(self):
        rows = self.eta(4410, (0.0, 0.12))
        self.assertEqual([r["months"] for r in rows], [28, 21])
        self.assertEqual([r["label"] for r in rows], ["апрель 2029", "сентябрь 2028"])

    def test_losing_market_has_no_date(self):
        """При −30% в год взносы не догоняют: даты нет, и это надо сказать прямо."""
        row = self.eta(4410, (-0.30,))[0]
        self.assertIsNone(row["months"])
        self.assertIsNone(row["when"])
        self.assertIn("не достигается", row["label"])

    def test_zero_contribution_without_return_has_no_date(self):
        row = self.eta(4410, (0.0,), monthly=0.0)[0]
        self.assertIsNone(row["months"])

    def test_already_reached(self):
        row = self.eta(10001, (0.0,))[0]
        self.assertEqual(row["months"], 0)
        self.assertEqual(row["label"], "цель уже достигнута")

    def test_month_label_crosses_the_year(self):
        self.assertEqual(goals.month_label(1, self.START), "январь 2027")
        self.assertEqual(goals.month_label(13, self.START), "январь 2028")
        self.assertEqual(goals.month_label(28, self.START), "апрель 2029")

    def test_line_is_shared_by_dashboard_and_report(self):
        line = goals.eta_line(4410, monthly=200, start=self.START)
        self.assertIn("📅", line)
        self.assertIn("$200", line)
        self.assertIn("апрель 2029", line)
        self.assertIn("сентябрь 2028", line)

    def test_line_is_empty_when_there_is_nothing_to_show(self):
        self.assertEqual(goals.eta_line(10001), "")


if __name__ == "__main__":
    unittest.main()
