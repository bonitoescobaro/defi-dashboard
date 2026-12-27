"""Тесты цели по портфелю: одна формула на дашборд и месячный отчёт."""

from __future__ import annotations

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


if __name__ == "__main__":
    unittest.main()
