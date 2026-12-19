"""Тесты витрины блючип-пулов: классы активов, отбор, одна пара — один пул."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import blue_chips


def pool(chain="Base", symbol="WETH-USDC", tvl=50_000_000, apy_base: float | None = 20.0,
         apy_reward: float | None = 5.0, project="uniswap-v3", outlier=False,
         volume=9_000_000, stable=False, mean30d: float | None = 15.0,
         tier="0.3%") -> dict:
    total = apy_base + apy_reward if (apy_base is not None and apy_reward is not None) else None
    return {
        "chain": chain, "project": project, "symbol": symbol, "tvlUsd": tvl,
        "apyBase": apy_base, "apyReward": apy_reward, "apy": total,
        "apyMean30d": mean30d, "apyBase7d": apy_base, "il7d": -0.2,
        "volumeUsd1d": volume, "outlier": outlier, "stablecoin": stable,
        "poolMeta": tier, "pool": "abc123-pool-id",
    }


class ClassifyTest(unittest.TestCase):
    def test_btc_and_eth_variants_collapse_to_one_class(self):
        for token in ("BTC", "WBTC", "cbBTC", "tBTC", "LBTC"):
            self.assertEqual(blue_chips.classify(token), "BTC", token)
        for token in ("ETH", "WETH", "wstETH", "rETH", "weETH"):
            self.assertEqual(blue_chips.classify(token), "ETH", token)

    def test_hype_gold_and_stocks(self):
        for token in ("HYPE", "WHYPE", "KHYPE", "LHYPE"):
            self.assertEqual(blue_chips.classify(token), "HYPE", token)
        for token in ("PAXG", "XAUT", "XAUT0", "XAUTO", "paxGOLD"):
            self.assertEqual(blue_chips.classify(token), "GOLD", token)
        cases = {
            "TSLAX": "STOCK:TSLA", "TSLAC": "STOCK:TSLA", "TSLA": "STOCK:TSLA",
            "WTSLAX": "STOCK:TSLA", "SUPERTSLA": "STOCK:TSLA", "YTSLAC": "STOCK:TSLA",
            "NVDAX": "STOCK:NVDA", "NVDAC": "STOCK:NVDA", "SPYON": "STOCK:SPY",
            "COINX": "STOCK:COIN", "MSTRX": "STOCK:MSTR", "QQQX": "STOCK:QQQ",
        }
        for token, expected in cases.items():
            self.assertEqual(blue_chips.classify(token), expected, token)

    def test_stablecoins_are_their_own_class(self):
        self.assertEqual(blue_chips.classify("USDC"), "USDC")
        self.assertEqual(blue_chips.classify("USDC.E"), "USDC")
        self.assertEqual(blue_chips.classify("sUSDe"), "USDE")

    def test_junk_is_not_a_blue_chip(self):
        """«COIN» тянет за собой мусор — приставки и окончания ограничены списком."""
        for token in ("FARTCOIN", "ABRCOIN", "PEPECOIN", "BCOIN", "MSTR2",
                      "COIN50", "HYPER", "SHITCOIN", "POOPCOIN", "AIRCOIN"):
            self.assertIsNone(blue_chips.classify(token), token)


class BlueChipFilterTest(unittest.TestCase):
    def test_good_pool_passes(self):
        self.assertTrue(blue_chips.is_blue_chip(blue_chips._norm_pool(pool())))

    def test_small_pool_is_rejected(self):
        """200% на пуле в $3к — приманка: с капиталом $5к туда не встанешь."""
        self.assertFalse(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(tvl=3_000))))

    def test_outlier_is_kept_but_marked(self):
        """Флаг аномалии не повод выбросить: под ним стоят пары самого Сергея."""
        norm = blue_chips._norm_pool(pool(outlier=True))
        self.assertTrue(blue_chips.is_blue_chip(norm))
        row = blue_chips.select([norm])[0]
        self.assertTrue(row["flagged"])
        self.assertFalse(blue_chips.select([blue_chips._norm_pool(pool())])[0]["flagged"])

    def test_pool_without_trading_or_fee_data_is_rejected(self):
        self.assertFalse(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(volume=0))))
        self.assertFalse(blue_chips.is_blue_chip(
            blue_chips._norm_pool(pool(apy_base=None, apy_reward=None))))

    def test_class_floors_keep_gold_and_stocks_visible(self):
        """Общий порог $10 млн выкинул бы золото и акции целиком — у них порог ниже."""
        gold = blue_chips._norm_pool(pool(symbol="PAXG-USDC", tvl=2_000_000))
        stock = blue_chips._norm_pool(pool(symbol="NVDAX-USDC", tvl=2_600_000))
        eth = blue_chips._norm_pool(pool(symbol="WETH-USDC", tvl=2_000_000))
        self.assertTrue(blue_chips.is_blue_chip(gold))
        self.assertTrue(blue_chips.is_blue_chip(stock))
        self.assertFalse(blue_chips.is_blue_chip(eth))

    def test_exotic_token_is_rejected(self):
        self.assertFalse(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(symbol="PEPE-USDC"))))

    def test_non_evm_chain_is_rejected(self):
        """Solana исключена: витрина только по EVM-сетям."""
        self.assertFalse(blue_chips.is_blue_chip(
            blue_chips._norm_pool(pool(chain="Solana", symbol="SOL-USDC"))))
        self.assertNotIn("Solana", blue_chips.CHAINS)

    def test_unknown_chain_is_rejected(self):
        self.assertFalse(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(chain="Gnosis"))))

    def test_single_token_and_three_token_pairs_are_rejected(self):
        self.assertFalse(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(symbol="USDC"))))
        self.assertFalse(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(symbol="USDC-USDT-DAI"))))

    def test_stable_and_wrapped_pairs_pass(self):
        for symbol in ("USDC-USDT", "WSTETH-WETH", "SUSDE-USDC", "WSOL-USDC",
                       "WHYPE-USDC", "PAXG-USDC", "XAUT0-USDC", "NVDAC-USDC", "TSLAX-USDC"):
            self.assertTrue(blue_chips.is_blue_chip(blue_chips._norm_pool(pool(symbol=symbol))),
                            symbol)


class SelectTest(unittest.TestCase):
    def test_one_pool_per_pair_keeps_the_best(self):
        """Иначе десятка строк уйдёт под ETH/USDC в разных тирах и на разных сетях."""
        rows = [pool(symbol="WETH-USDC", apy_base=12.0, chain="Ethereum", tier="0.05%"),
                pool(symbol="WETH-USDC", apy_base=48.0, chain="Base", tier="0.3%"),
                pool(symbol="USDC-WETH", apy_base=30.0, chain="Arbitrum", tier="0.05%")]
        out = blue_chips.select(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["pair"], "ETH–USDC")
        self.assertEqual(out[0]["chain"], "Base")
        self.assertAlmostEqual(out[0]["apy_base"], 48.0)
        self.assertIn("WETH-USDC", out[0]["instrument"])
        self.assertIn("0.3%", out[0]["instrument"])

    def test_different_pairs_all_stay(self):
        rows = [pool(symbol="WETH-USDC", apy_base=10.0),
                pool(symbol="WBTC-WETH", apy_base=9.0),
                pool(symbol="WHYPE-USDC", apy_base=8.0),
                pool(symbol="PAXG-USDC", apy_base=7.0),
                pool(symbol="NVDAC-USDC", apy_base=6.0)]
        out = blue_chips.select(rows)
        self.assertEqual([r["pair"] for r in out],
                         ["ETH–USDC", "BTC–ETH", "HYPE–USDC", "GOLD–USDC", "NVDA–USDC"])

    def test_btc_variants_do_not_duplicate_the_pair(self):
        rows = [pool(symbol="WBTC-WETH", apy_base=10.0, chain="Ethereum"),
                pool(symbol="CBBTC-WETH", apy_base=25.0, chain="Base")]
        out = blue_chips.select(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["pair"], "BTC–ETH")
        self.assertEqual(out[0]["chain"], "Base")

    def test_sorted_by_fee_yield_not_by_emissions(self):
        rows = [pool(symbol="WETH-USDC", apy_base=10.0, apy_reward=900.0),
                pool(symbol="WBTC-WETH", apy_base=30.0, apy_reward=0.0)]
        out = blue_chips.select(rows)
        self.assertEqual(out[0]["pair"], "BTC–ETH")
        self.assertEqual(out[0]["apy_base"], 30.0)
        self.assertEqual(out[1]["apy_reward"], 900.0)

    def test_sort_by_30d_mean_and_volume(self):
        rows = [pool(symbol="WETH-USDC", apy_base=40.0, mean30d=5.0, volume=100),
                pool(symbol="WBTC-WETH", apy_base=10.0, mean30d=35.0, volume=99_000_000)]
        self.assertEqual(blue_chips.select(rows, sort_by="apyMean30d")[0]["pair"], "BTC–ETH")
        self.assertEqual(blue_chips.select(rows, sort_by="volume")[0]["pair"], "BTC–ETH")
        self.assertEqual(blue_chips.select(rows, sort_by="apyBase")[0]["pair"], "ETH–USDC")

    def test_limit_and_fields(self):
        bases = ("WETH", "WBTC", "WHYPE", "PAXG", "NVDAC", "TSLAX", "MSTRX")
        rows = [pool(symbol=f"{base}-USDC", apy_base=float(i)) for i, base in enumerate(bases)]
        out = blue_chips.select(rows, limit=3)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0]["apy_base"], 6.0)
        for field in ("pair", "instrument", "chain", "project", "tvl", "apy_base",
                      "apy_reward", "apy_mean30d", "volume_24h", "flagged", "pool_id", "url"):
            self.assertIn(field, out[0])
        self.assertTrue(out[0]["url"].startswith("https://defillama.com/yields/pool/"))

    def test_dust_and_exotics_never_reach_the_showcase(self):
        rows = [pool(tvl=5_000), pool(symbol="PEPE-USDC"), pool()]
        out = blue_chips.select(rows)
        self.assertEqual(len(out), 1)

    def test_pool_without_fee_yield_is_excluded(self):
        rows = [pool(apy_base=None, apy_reward=None), pool(apy_base=5.0)]
        out = blue_chips.select(rows)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["apy_base"], 5.0)


class SnapshotTest(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blue_chips.json"
            with mock.patch.object(blue_chips, "SNAPSHOT", path):
                self.assertEqual(blue_chips.load_snapshot()["rows"], [])
                rows = blue_chips.select([pool()], limit=1)
                blue_chips.save_snapshot(rows)
                back = blue_chips.load_snapshot()
                self.assertEqual(len(back["rows"]), 1)
                self.assertTrue(back["read_at"])

    def test_broken_file_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blue_chips.json"
            path.write_text("{не json", encoding="utf-8")
            with mock.patch.object(blue_chips, "SNAPSHOT", path):
                self.assertEqual(blue_chips.load_snapshot()["rows"], [])


class CommittedSnapshotTest(unittest.TestCase):
    def test_committed_snapshot_has_no_non_evm_chains(self):
        """Снимок в репозитории — то, что увидит облако при сбое сети.

        Если правила отбора поменялись, а снимок пересобрать забыли, витрина
        покажет старый список: Solana так и оставалась на экране после удаления.
        """
        snap = blue_chips.load_snapshot()
        if not snap["rows"]:
            self.skipTest("снимка витрины ещё нет")
        for row in snap["rows"]:
            self.assertIn(row["chain"], blue_chips.CHAINS, row["chain"])


if __name__ == "__main__":
    unittest.main()
