"""Тесты наблюдателя за LP-позициями: границы, темп комиссий, события."""

from __future__ import annotations

import unittest

from src import watch
from src.cl import price_in_quote

D0, D1 = 18, 6


def position(tick: int, lower: int, upper: int, price: float, *, in_range: bool = True,
             key: str = "arbitrum:1", pair: str = "WETH/USDC",
             venue: str = "Uniswap v3") -> dict:
    return {
        "key": key, "venue": venue, "chain": "arbitrum", "pair": pair,
        "in_range": in_range, "price_quote": price, "tick": tick,
        "tick_lower": lower, "tick_upper": upper,
        "decimals0": D0, "decimals1": D1, "capital_usd": 100.0,
    }


# Тик −203 883 ≈ ETH $1 400: полоса тиков берётся вокруг него, границы считает
# сама библиотека — тест проверяет расстояния, а не математику цены из тика.
TICK = -203_883
LOW, HIGH = TICK - 20_000, TICK + 20_000
PRICE = price_in_quote(TICK, D0, D1)


def record(date: str, read_at: str, fees: float, key: str = "arbitrum:1",
           in_range: bool = True) -> dict:
    return {"key": key, "date": date, "read_at": read_at, "fees_usd": fees,
            "in_range": in_range, "apr_pct": 10.0}


class DistancesTest(unittest.TestCase):
    def test_price_inside_band_has_positive_gaps(self):
        d = watch.distances(position(TICK, LOW, HIGH, PRICE))
        self.assertGreater(d["to_lower"], 0)
        self.assertGreater(d["to_upper"], 0)
        self.assertIn(d["nearest"], ("нижней", "верхней"))

    def test_price_below_band_is_negative(self):
        lower = watch.bounds(position(TICK, LOW, HIGH, PRICE))["lower"]
        d = watch.distances(position(TICK, LOW, HIGH, lower * 0.9))
        self.assertLess(d["to_lower"], 0)
        self.assertEqual(d["nearest"], "нижней")

    def test_bounds_match_price_helper(self):
        b = watch.bounds(position(TICK, LOW, HIGH, PRICE))
        self.assertAlmostEqual(b["lower"], price_in_quote(LOW, D0, D1))
        self.assertAlmostEqual(b["upper"], price_in_quote(HIGH, D0, D1))

    def test_missing_price_gives_empty_gaps(self):
        d = watch.distances(position(TICK, LOW, HIGH, 0))
        self.assertIsNone(d["to_lower"])
        self.assertIsNone(d["nearest"])


class FeeRateTest(unittest.TestCase):
    def test_rate_from_two_in_range_points(self):
        rows = [record("2026-12-16", "2026-12-16T09:00:00+00:00", 0.10),
                record("2026-12-17", "2026-12-17T09:00:00+00:00", 0.14)]
        self.assertAlmostEqual(watch.daily_fee_rate(rows, "arbitrum:1"), 0.04)

    def test_out_of_range_points_are_ignored(self):
        """Пока позиция вне диапазона, комиссии не капают: такие отрезки занижают темп."""
        rows = [record("2026-12-16", "2026-12-16T09:00:00+00:00", 0.10),
                record("2026-12-17", "2026-12-17T09:00:00+00:00", 0.10, in_range=False),
                record("2026-12-18", "2026-12-18T09:00:00+00:00", 0.18)]
        self.assertAlmostEqual(watch.daily_fee_rate(rows, "arbitrum:1"), 0.04)

    def test_fables_style_position_gets_the_same_key_as_history(self):
        """В строке Fables нет поля «key»: ключ — сеть плюс диапазон, иначе темп не найдётся."""
        p = {"venue": "", "pair": "ETH/USDG", "range_id": "0xAbC", "in_range": True,
             "price_quote": price_in_quote(TICK, D0, D1), "tick": TICK,
             "tick_lower": LOW, "tick_upper": HIGH}
        self.assertEqual(watch.watch(p)["key"], "robinhood:0xabc")

    def test_foreign_key_and_empty_history(self):
        rows = [record("2026-12-16", "2026-12-16T09:00:00+00:00", 0.10, key="base:2"),
                record("2026-12-17", "2026-12-17T09:00:00+00:00", 0.14, key="base:2")]
        self.assertIsNone(watch.daily_fee_rate(rows, "arbitrum:1"))
        self.assertIsNone(watch.daily_fee_rate([], "arbitrum:1"))


class StatusTest(unittest.TestCase):
    def test_out_of_range_wins_over_distance(self):
        w = watch.watch(position(TICK, LOW, HIGH, PRICE, in_range=False))
        self.assertEqual(w["status"], "вне диапазона")

    def test_near_when_close_to_edge(self):
        near = price_in_quote(HIGH, D0, D1) * 0.99     # цена в 1% под верхней границей
        w = watch.watch(position(TICK, LOW, HIGH, near))
        self.assertEqual(w["status"], "у границы")
        self.assertEqual(w["nearest"], "верхней")

    def test_far_from_edges_is_calm(self):
        mid = (price_in_quote(LOW, D0, D1) + price_in_quote(HIGH, D0, D1)) / 2
        self.assertEqual(watch.watch(position(TICK, LOW, HIGH, mid))["status"], "в диапазоне")


class TransitionsTest(unittest.TestCase):
    NOW = 1_800_000_000.0

    def states(self, status: str, in_range: bool) -> list[dict]:
        return [watch.watch(position(TICK, LOW, HIGH, PRICE, in_range=in_range))]

    def test_first_sighting_out_of_range_fires(self):
        alerts = watch.transitions(self.states("вне диапазона", False), {"positions": {}}, self.NOW)
        self.assertEqual([a["kind"] for a in alerts], ["out"])

    def test_calm_position_never_fires(self):
        self.assertEqual(watch.transitions(self.states("в диапазоне", True), {"positions": {}}, self.NOW), [])

    def test_out_of_range_does_not_repeat_within_12h(self):
        now = 1_768_507_200.0
        prev = {"positions": {"arbitrum:1": {"status": "вне диапазона",
                                             "notified_at": watch._iso(now - 3600)}}}
        self.assertEqual(watch.transitions(self.states("вне диапазона", False), prev, now), [])

    def test_out_of_range_repeats_after_12h(self):
        prev = {"positions": {"arbitrum:1": {"status": "вне диапазона",
                                             "notified_at": watch._iso(self.NOW - 13 * 3600)}}}
        alerts = watch.transitions(self.states("вне диапазона", False), prev, self.NOW)
        self.assertEqual([a["kind"] for a in alerts], ["out_again"])
        self.assertAlmostEqual(alerts[0]["hours_out"], 13.0, places=1)

    def test_return_inside_fires_back(self):
        prev = {"positions": {"arbitrum:1": {"status": "вне диапазона"}}}
        alerts = watch.transitions(self.states("в диапазоне", True), prev, self.NOW)
        self.assertEqual([a["kind"] for a in alerts], ["back"])

    def test_approaching_edge_fires_only_on_change(self):
        near_price = price_in_quote(HIGH, D0, D1) * 0.99
        states = [watch.watch(position(TICK, LOW, HIGH, near_price))]
        self.assertEqual([a["kind"] for a in watch.transitions(states, {"positions": {}}, self.NOW)], ["near"])
        prev = {"positions": {"arbitrum:1": {"status": "у границы"}}}
        self.assertEqual(watch.transitions(states, prev, self.NOW), [])


class StateTest(unittest.TestCase):
    NOW = 1_800_000_000.0

    def test_since_kept_while_status_unchanged_and_set_on_fire(self):
        states = [watch.watch(position(TICK, LOW, HIGH, PRICE, in_range=False))]
        first = watch.state_of(states, {"positions": {}}, [{"key": "arbitrum:1", "kind": "out"}], self.NOW)
        entry = first["positions"]["arbitrum:1"]
        self.assertEqual(entry["status"], "вне диапазона")
        self.assertTrue(entry["notified_at"])

        later = watch.state_of(states, first, [], self.NOW + 3600)
        self.assertEqual(later["positions"]["arbitrum:1"]["since"], entry["since"])
        self.assertEqual(later["positions"]["arbitrum:1"]["notified_at"], entry["notified_at"])

    def test_vanished_position_is_dropped(self):
        prev = {"positions": {"base:99": {"status": "вне диапазона"},
                              "arbitrum:1": {"status": "в диапазоне"}}}
        states = [watch.watch(position(TICK, LOW, HIGH, PRICE))]
        out = watch.state_of(states, prev, [], self.NOW)
        self.assertNotIn("base:99", out["positions"])
        self.assertIn("arbitrum:1", out["positions"])


class MessageTest(unittest.TestCase):
    def test_out_of_range_message_carries_band_and_rate(self):
        state = watch.watch(position(TICK, LOW, HIGH, PRICE * 0.5, in_range=False),
                            [record("2026-12-16", "2026-12-16T09:00:00+00:00", 0.1),
                             record("2026-12-17", "2026-12-17T09:00:00+00:00", 0.14)])
        text = watch.message({**state, "kind": "out"})
        self.assertIn("вне диапазона", text)
        self.assertIn("Uniswap v3", text)
        self.assertIn("Темп был", text)

    def test_unknown_kind_falls_back_to_neutral_line(self):
        state = watch.watch(position(TICK, LOW, HIGH, PRICE))
        self.assertIn("Изменение по позиции", watch.message({**state, "kind": "?"}))


if __name__ == "__main__":
    unittest.main()
