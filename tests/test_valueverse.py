"""Тесты разбора ответов Valueverse.

Сеть в тестах не дёргается: ответы API собираются вручную в той же форме, что
приходит от /tokens/{slug}?include=valuations. Проверяется именно разбор —
ссылки метрик, пересчёт потока в годовой, поведение на пропусках.
"""

from __future__ import annotations

import unittest

from src.valueverse import TOKENS, _rank_rows, annualized, parse_token


def metric(metric_id: str, value: str | None, label: str = "метрика", state: str = "available") -> dict:
    """Метрика в форме ответа API (значение — строка, как отдаёт сервер)."""
    return {
        "id": metric_id,
        "label": label,
        "latest": {"date": "2026-12-12", "state": state, "value": value},
        "unit": {"kind": "currency"},
    }


def payload(*, category: str = "core", with_valuations: bool = True) -> dict:
    """Мини-ответ карточки токена: база 44 451 068, поток 30д 518 054 → 7,05×."""
    base = 44_451_068.0
    flow_30d = 518_054.0
    metrics = {
        "capital.max": metric("capital.max", str(base), "Max capital"),
        "valuation.max.p_fcf.30d": metric("valuation.max.p_fcf.30d", "7.05"),
        "valuation.max.p_fcf.7d": metric("valuation.max.p_fcf.7d", "5.77"),
        "valuation.max.p_fcf.90d": metric("valuation.max.p_fcf.90d", "5.51"),
        "valuation.max.p_fcf.180d": metric("valuation.max.p_fcf.180d", "5.95"),
        "valuation.max.p_fcf.365d": metric("valuation.max.p_fcf.365d", "4.69"),
        "valuation.max.p_fcf.annualized": metric("valuation.max.p_fcf.annualized", "4.69"),
        "cashflow.max.fees_and_bribes.30d": metric("cashflow.max.fees_and_bribes.30d", str(flow_30d), "Max fees · 30d"),
        "cashflow.max.fees_and_bribes.7d": metric("cashflow.max.fees_and_bribes.7d", "147704"),
        "cashflow.max.fees_and_bribes.90d": metric("cashflow.max.fees_and_bribes.90d", "1989114"),
        "cashflow.max.fees_and_bribes.180d": metric("cashflow.max.fees_and_bribes.180d", "3683784"),
        "cashflow.max.fees_and_bribes.365d": metric("cashflow.max.fees_and_bribes.365d", "9477823"),
        "cashflow.max.fees_and_bribes.annualized": metric("cashflow.max.fees_and_bribes.annualized", "9477823"),
    }
    windows = ("7d", "30d", "90d", "180d", "365d", "annualized")
    scenario = {
        "id": "max",
        "label": "Max",
        "kind": "scenario",
        "roles": ["max"],
        "eligibility": "Direct veCRV capital, votes excluded.",
        "description": "Direct veCRV capital divided by annualized Max cashflow.",
        "capital_base": {"metric_id": "capital.max"},
        "p_fcf": {w: {"metric_id": f"valuation.max.p_fcf.{w}"} for w in windows},
        "cashflow": {w: {"metric_id": f"cashflow.max.fees_and_bribes.{w}"} for w in windows},
    }
    # Поток 365d в этом примере пустой: проверяем, что окно не превращается в ноль.
    metrics.pop("cashflow.max.fees_and_bribes.365d")

    data: dict = {
        "slug": "crv",
        "symbol": "CRV",
        "name": "Curve DAO",
        "category": category,
        "tokenomics": "ve",
        "url": "https://app.valueverse.ai/token/crv",
        "quote": {"value": "0.12576043364730236", "state": "available"},
        "metric_count": len(metrics),
        "ranked_valuation_id": "max" if with_valuations else None,
        "valuations": [scenario] if with_valuations else [],
        "metrics": metrics,
    }
    return {"data": data, "meta": {"as_of": "2026-12-13T12:58:11.409778Z"}}


class ParseTokenTest(unittest.TestCase):
    def test_all_windows_read(self):
        row = parse_token(payload())
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["base"], 44_451_068.0)
        self.assertEqual(row["capital_label"], "Max capital")
        self.assertEqual(row["scenario_label"], "Max")
        self.assertEqual(row["windows"]["30d"]["flow"], 518_054.0)
        self.assertEqual(row["windows"]["30d"]["p_fcf"], 7.05)

    def test_annualized_flow_matches_api_multiple(self):
        """Годовой поток из окна должен воспроизводить P/FCFt самого API."""
        row = parse_token(payload())
        for window in ("7d", "30d", "90d", "180d"):
            window_row = row["windows"][window]
            derived = row["base"] / window_row["annualized"]
            self.assertAlmostEqual(derived, window_row["p_fcf"], places=2, msg=window)

    def test_annualized_window_is_not_rescaled(self):
        row = parse_token(payload())
        self.assertEqual(row["windows"]["annualized"]["annualized"], row["windows"]["annualized"]["flow"])

    def test_missing_metric_is_none_not_zero(self):
        """Окно без метрики — прочерк: ноль соврал бы «поток был, и он нулевой»."""
        row = parse_token(payload())
        self.assertIsNone(row["windows"]["365d"]["flow"])
        self.assertIsNone(row["windows"]["365d"]["annualized"])
        self.assertEqual(row["windows"]["365d"]["p_fcf"], 4.69)

    def test_unavailable_state_is_none(self):
        data = payload()
        data["data"]["metrics"]["cashflow.max.fees_and_bribes.30d"]["latest"]["state"] = "unavailable"
        row = parse_token(data)
        self.assertIsNone(row["windows"]["30d"]["flow"])

    def test_empty_value_is_none(self):
        data = payload()
        data["data"]["metrics"]["capital.max"]["latest"]["value"] = ""
        row = parse_token(data)
        self.assertIsNone(row["base"])

    def test_roadmap_token_has_no_calculation(self):
        row = parse_token(payload(category="roadmap", with_valuations=False))
        self.assertNotEqual(row["status"], "ok")
        self.assertEqual(row["status"], "roadmap")
        self.assertIsNone(row["base"])
        self.assertEqual(row["windows"], {})

    def test_price_from_quote(self):
        row = parse_token(payload())
        self.assertAlmostEqual(row["price"], 0.12576043364730236)


class AnnualizedTest(unittest.TestCase):
    def test_window_scaling(self):
        week = annualized(100.0, "7d")
        month = annualized(100.0, "30d")
        year = annualized(100.0, "annualized")
        assert week is not None and month is not None and year is not None
        self.assertAlmostEqual(month, 100 * 365 / 30)
        self.assertAlmostEqual(week, 100 * 365 / 7)
        self.assertAlmostEqual(year, 100.0)

    def test_none_stays_none(self):
        self.assertIsNone(annualized(None, "30d"))


class RankingTest(unittest.TestCase):
    def rows(self) -> list[dict]:
        def row(slug: str, symbol: str, category, value: float | None) -> dict:
            return {
                "slug": slug,
                "symbol": symbol,
                "category": category,
                "windows": {"30d": {"p_fcf": value}},
            }

        return [
            row("uni", "UNI", "extended", 37.32),
            row("crv", "CRV", "core", 7.05),
            row("hydx", "HYDX", "frontier", 0.98),
            row("velo", "VELO", None, 10.68),          # устаревший: вне ранкинга
            row("cow", "COW", "roadmap", None),        # расчёта нет
        ]

    def test_ranked_by_ascending_multiple(self):
        rows = _rank_rows(self.rows(), "30d")
        ranked = sorted((r for r in rows if r["rank"]), key=lambda r: r["rank"])
        self.assertEqual([(r["symbol"], r["rank"]) for r in ranked], [("HYDX", 1), ("CRV", 2), ("UNI", 3)])

    def test_deprecated_and_roadmap_unranked(self):
        rows = {r["symbol"]: r for r in _rank_rows(self.rows(), "30d")}
        self.assertIsNone(rows["VELO"]["rank"])
        self.assertIsNone(rows["COW"]["rank"])

    def test_rank_reset_between_calls(self):
        """Место не должно «залипать» с прошлого окна."""
        rows = self.rows()
        _rank_rows(rows, "30d")
        self.assertIsNone([r for r in rows if r["symbol"] == "VELO"][0]["rank"])


class TokenListTest(unittest.TestCase):
    def test_slugs_unique_and_lowercase(self):
        slugs = [t["slug"] for t in TOKENS]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertTrue(all(s == s.lower() for s in slugs))

    def test_symbols_present(self):
        self.assertTrue(all(t.get("symbol") for t in TOKENS))
        self.assertIn("crv", [t["slug"] for t in TOKENS])


if __name__ == "__main__":
    unittest.main()
