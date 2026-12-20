"""Тесты отбора кампаний Merkl.

Проверяется не сеть, а правила: какие активы считаются своими, сколько можно
занести, как делится награда и почему порядок строк — деньги, а не проценты.
"""

from __future__ import annotations

import unittest

from src import merkl


def campaign(*, action="POOL", chain="Ethereum", tokens=("WETH", "USDC"), apr=10.0,
             tvl=1_000_000.0, daily=1000.0, protocol="Test", name="Provide liquidity to X",
             ends=None, rewards=(("USDC", 1_000_000, 6, 1.0),), url="https://example.org"):
    """Кампания в форме ответа Merkl."""
    return {
        "id": "1",
        "action": action,
        "chain": {"id": 1, "name": chain},
        "chainId": 1,
        "protocol": {"id": "test", "name": protocol},
        "name": name,
        "status": "LIVE",
        "apr": apr,
        "nativeApr": 0.5,
        "tvl": tvl,
        "dailyRewards": daily,
        "latestCampaignEnd": ends,
        "depositUrl": url,
        "howToSteps": [],
        "tokens": [
            {"symbol": s, "decimals": 18, "address": f"0x{i}", "price": 1.0}
            for i, s in enumerate(tokens)
        ],
        "rewardsRecord": {"total": daily, "breakdowns": [
            {"amount": str(int(amount)), "token": {"symbol": sym, "decimals": dec, "price": price}}
            for sym, amount, dec, price in rewards
        ]},
    }


class NormalizeTest(unittest.TestCase):
    def test_action_and_need_are_russian(self):
        self.assertEqual(merkl.normalize(campaign(action="HOLD"))["need"], "держать")
        self.assertEqual(merkl.normalize(campaign(action="BORROW"))["need"], "занять")
        self.assertEqual(merkl.normalize(campaign(action="POOL"))["need"], "LP-пул")

    def test_non_evm_chain_is_flagged(self):
        self.assertFalse(merkl.normalize(campaign(chain="Stellar"))["evm"])
        self.assertTrue(merkl.normalize(campaign(chain="HyperEVM"))["evm"])

    def test_lp_flag_and_what(self):
        opp = merkl.normalize(campaign(tokens=("WETH", "USDC")))
        self.assertTrue(opp["lp"])
        self.assertEqual(opp["what"], "WETH/USDC")
        self.assertFalse(merkl.normalize(campaign(tokens=("USDC",)))["lp"])

    def test_lp_flag_only_for_pools(self):
        """Два токена у лендинга — это vault и его базовый актив, а не две ноги."""
        self.assertTrue(merkl.normalize(campaign(tokens=("WETH", "USDC")))["lp"])
        self.assertFalse(merkl.normalize(campaign(action="LEND", tokens=("USDC", "morUSDC")))["lp"])

    def test_ends_label_is_readable(self):
        opp = merkl.normalize(campaign(ends="1798135200"))
        self.assertEqual(opp["ends"], 1798135200)
        self.assertEqual(opp["ends_label"], "24.12.26")
        self.assertEqual(merkl.normalize(campaign(ends=None))["ends_label"], "")


class TokenClassTest(unittest.TestCase):
    def test_wrappers_map_to_one_class(self):
        for symbol in ("WETH", "wETH", "wstETH", "stETH", "weETH"):
            self.assertEqual(merkl._class_of(symbol), "ETH", symbol)
        for symbol in ("WBTC", "cbBTC", "earnCBTC", "tBTC"):
            self.assertEqual(merkl._class_of(symbol), "BTC", symbol)

    def test_own_assets_are_known(self):
        for symbol, cls in (("AERO", "AERO"), ("CRV", "CRV"), ("cvxCRV", "CRV"),
                            ("CVX", "CVX"), ("LDO", "LDO"), ("ARB", "ARB"),
                            ("WHYPE", "HYPE"), ("USDT0", "USDT"), ("JUP", "JUP")):
            self.assertEqual(merkl._class_of(symbol), cls, symbol)

    def test_junk_is_not_a_class(self):
        self.assertIsNone(merkl._class_of("PEPE"))
        self.assertIsNone(merkl._class_of(""))

    def test_one_ticker_one_class(self):
        """Столкновение тикеров разъедет размер позиции — индекс его не пропускает."""
        bad = dict(merkl.TOKEN_CLASSES)
        bad["LDO"] = ("WETH",)   # WETH уже принадлежит ETH
        original = merkl.TOKEN_CLASSES
        merkl.TOKEN_CLASSES = bad
        try:
            with self.assertRaises(ValueError):
                merkl._index_aliases()
        finally:
            merkl.TOKEN_CLASSES = original


class RewardSplitTest(unittest.TestCase):
    def test_reward_is_measured_in_money_not_in_tickers(self):
        """Looputo: «платят LOP + wETH», а в деньгах это чистый wETH."""
        opp = merkl.normalize(campaign(rewards=(
            ("wETH", int(0.28 * 10**18), 18, 1500.0),
            ("LOP", int(2_500_000 * 10**18), 18, 0.0),
        )))
        self.assertIn("wETH 100%", opp["pays"])
        self.assertAlmostEqual(opp["major_pct"], 100.0)
        self.assertTrue(opp["reward_major"])

    def test_reward_in_protocol_token_is_not_money(self):
        opp = merkl.normalize(campaign(rewards=(("YO", int(5000 * 10**18), 18, 0.09),)))
        self.assertEqual(opp["pays"], "YO 100%")
        self.assertAlmostEqual(opp["major_pct"], 0.0)
        self.assertFalse(opp["reward_major"])

    def test_split_shows_shares_and_counts_the_rest(self):
        opp = merkl.normalize(campaign(rewards=(
            ("USDC", 60_000_000, 6, 1.0),
            ("ETH", int(0.01 * 10**18), 18, 1500.0),
            ("JUNK", int(1000 * 10**18), 18, 0.01),
        )))
        self.assertEqual(opp["pays"], "USDC 71% + ETH 18% +1")
        self.assertAlmostEqual(opp["major_pct"], 88.2, places=1)

    def test_broken_breakdown_does_not_crash(self):
        raw = campaign()
        raw["rewardsRecord"]["breakdowns"].append({"amount": "нет", "token": {"symbol": "X"}})
        self.assertEqual(merkl.normalize(raw)["pays"], "USDC 100%")


class CapacityTest(unittest.TestCase):
    def setUp(self):
        self.hold = {"ETH": 2000.0, "USDC": 100.0, "BTC": 700.0, "AERO": 300.0}

    def test_single_token_uses_what_i_have(self):
        opp = merkl.normalize(campaign(action="LEND", tokens=("WETH",)))
        cap, note = merkl.capacity(opp, self.hold)
        self.assertEqual(cap, 2000.0)
        self.assertEqual(note, "")

    def test_any_listed_token_counts_for_hold(self):
        """У Merkl в списке и vault-токен, и базовый: годится тот, что есть."""
        opp = merkl.normalize(campaign(action="HOLD", tokens=("USDrf", "USDC")))
        cap, _ = merkl.capacity(opp, self.hold)
        self.assertEqual(cap, 100.0)

    def test_lp_needs_both_legs_and_limits_by_the_smaller(self):
        opp = merkl.normalize(campaign(tokens=("WETH", "USDC")))
        cap, note = merkl.capacity(opp, self.hold)
        self.assertEqual(cap, 100.0)   # USDC меньше ETH
        self.assertEqual(note, "")

    def test_lp_with_a_leg_i_do_not_have_needs_buying(self):
        opp = merkl.normalize(campaign(tokens=("WETH", "SGLD")))
        cap, note = merkl.capacity(opp, self.hold)
        self.assertEqual(cap, 0.0)
        self.assertIn("SGLD", note)

    def test_asset_i_do_not_hold_is_named(self):
        """Кампания требует токен, которого у меня нет: так и пишем, а не «нечем»."""
        opp = merkl.normalize(campaign(action="HOLD", tokens=("wARS", "KPK_wARS")))
        cap, note = merkl.capacity(opp, self.hold)
        self.assertEqual(cap, 0.0)
        self.assertIn("wARS", note)


class IncomeTest(unittest.TestCase):
    def test_income_follows_the_share_not_the_rate(self):
        """Награды делятся пропорционально: доход = daily × доля в пуле."""
        # daily $1000, TVL $100к, вношу $250 → доля 250/100250 = 0,249%
        self.assertAlmostEqual(merkl.income(1000.0, 100_000.0, 250.0),
                               365 * 1000 * 250 / 100_250, places=6)

    def test_dilution_shows_in_apr_after(self):
        self.assertAlmostEqual(merkl.apr_after(1_000.0, 1_000.0), 50.0)

    def test_zero_deposit_gives_nothing(self):
        self.assertEqual(merkl.income(1000.0, 100_000.0, 0.0), 0.0)

    def test_dust_tvl_is_flagged(self):
        self.assertTrue(merkl.normalize(campaign(tvl=1000.0))["tvl_dust"])
        self.assertFalse(merkl.normalize(campaign(tvl=500_000.0))["tvl_dust"])


class SelectTest(unittest.TestCase):
    def setUp(self):
        self.hold = {"ETH": 2000.0, "USDC": 100.0, "AERO": 300.0}

    def test_own_assets_only_and_sorted_by_campaign_money(self):
        short = campaign(tokens=("WETH",), apr=100.0, daily=500.0, tvl=200_000.0,
                         ends="1798135200")
        long = campaign(tokens=("WETH",), apr=5.0, daily=50.0, tvl=200_000.0,
                        ends="1820000000")
        rows = merkl.select([short, long], self.hold, amount=250.0, min_tvl=100_000.0)
        self.assertEqual(len(rows), 2)
        # короткая кампания с большим процентом за время жизни даёт больше
        self.assertGreater(rows[0]["per_campaign"], rows[1]["per_campaign"])

    def test_foreign_token_is_kept_but_marked_and_can_be_filtered(self):
        """Чужой актив не выбрасываем молча: показываем как «докупать», а по просьбе — прячем."""
        opps = [campaign(tokens=("PEPE", "USDC"))]
        rows = merkl.select(opps, self.hold)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["mine_usd"], 0.0)
        self.assertIn("PEPE", rows[0]["missing"])
        self.assertEqual(merkl.select(opps, self.hold, affordable_only=True), [])

    def test_tvl_floor_drops_honeypots(self):
        rows = merkl.select([campaign(tokens=("WETH",), tvl=50_000.0, apr=5000.0)],
                            self.hold, min_tvl=100_000.0)
        self.assertEqual(rows, [])

    def test_non_evm_is_excluded(self):
        rows = merkl.select([campaign(tokens=("WETH",), chain="Stellar")], self.hold)
        self.assertEqual(rows, [])
        rows = merkl.select([campaign(tokens=("WETH",), chain="Stellar")], self.hold,
                            evm_only=False)
        self.assertEqual(len(rows), 1)

    def test_affordable_only_keeps_what_i_can_enter(self):
        mine = campaign(tokens=("WETH",))
        theirs = campaign(tokens=("SGLD", "USDC"))
        rows = merkl.select([mine, theirs], self.hold, affordable_only=True)
        self.assertEqual([r["what"] for r in rows], ["WETH"])

    def test_actions_filter(self):
        pool = campaign(action="POOL", tokens=("WETH",))
        lend = campaign(action="LEND", tokens=("WETH",))
        rows = merkl.select([pool, lend], self.hold, actions=("LEND",))
        self.assertEqual([r["action"] for r in rows], ["LEND"])

    def test_deposit_is_capped_by_what_i_have(self):
        rows = merkl.select([campaign(tokens=("WETH",))], self.hold, amount=2500.0)
        self.assertEqual(rows[0]["deposit"], 2000.0)   # у меня только $2000 ETH
        self.assertEqual(rows[0]["mine_usd"], 2000.0)

    def test_campaign_money_is_the_part_paid_in_real_tokens(self):
        rows = merkl.select([campaign(tokens=("WETH",), rewards=(("JUNK", 10**21, 18, 0.01),))],
                            self.hold, amount=250.0)
        self.assertEqual(rows[0]["per_year_money"], 0.0)
        self.assertGreater(rows[0]["per_year"], 0.0)


class ByAssetTest(unittest.TestCase):
    def test_zero_campaigns_is_an_answer(self):
        """По AERO и CRV кампаний нет — счётчик обязан это показать, а не молчать."""
        opps = [campaign(tokens=("WETH", "USDC")), campaign(tokens=("AERO",))]
        counts = merkl.by_asset(opps, min_tvl=0.0)
        self.assertEqual(counts["ETH"], 1)
        self.assertEqual(counts["AERO"], 1)
        self.assertEqual(counts["CRV"], 0)

    def test_floor_applies(self):
        counts = merkl.by_asset([campaign(tokens=("WETH",), tvl=1000.0)], min_tvl=100_000.0)
        self.assertEqual(counts["ETH"], 0)


class SnapshotTest(unittest.TestCase):
    def test_committed_snapshot_has_no_non_evm_chains(self):
        """Снимок в репозитории показывает Cloud при сбое сети — он тоже только EVM."""
        snap = merkl.load_snapshot()
        if not snap["rows"]:
            self.skipTest("снимка наград ещё нет")
        for row in snap["rows"]:
            self.assertTrue(row["evm"], row["chain"])

    def test_snapshot_round_trip(self):
        rows = merkl.select([campaign(tokens=("WETH",))], {"ETH": 100.0}, amount=100.0)
        saved = merkl.SNAPSHOT
        try:
            merkl.SNAPSHOT = saved.parent / ".tmp_merkl_test.json"
            merkl.save_snapshot(rows)
            back = merkl.load_snapshot()
            self.assertEqual(len(back["rows"]), len(rows))
            self.assertTrue(back["read_at"])
        finally:
            merkl.SNAPSHOT.unlink(missing_ok=True)
            merkl.SNAPSHOT = saved

    def test_missing_snapshot_is_empty_not_an_error(self):
        saved = merkl.SNAPSHOT
        try:
            merkl.SNAPSHOT = saved.parent / ".tmp_merkl_missing.json"
            self.assertEqual(merkl.load_snapshot()["rows"], [])
        finally:
            merkl.SNAPSHOT = saved


if __name__ == "__main__":
    unittest.main()
