"""Тесты чтения позиций Fables с цепи.

Сеть в тестах не дёргается: ответы контракта собираются вручную побайтово, как
их вернул бы RPC. Так проверяется именно разбор, а не наша же кодировка.
"""

from __future__ import annotations

import unittest

from src.fables import (
    RANGE_FIELDS,
    SEL_TOKEN_STATES,
    SEL_USER_RANGES,
    _signed,
    build_position,
    decode_token_states,
    decode_user_ranges,
    encode_token_states,
    encode_user_ranges,
    summarize,
    value_in_quote,
)

ETH = "0x00000000000000000000000000000000000000aa"
USDG = "0x00000000000000000000000000000000000000bb"
HOOK = "0x06a889870C8f83640D6816319f72e2aA579b6080"
OWNER = "0x64688f4adc3f72cdb44d07e4879c724cd7025696"


def _w(value: int) -> str:
    return f"{value & ((1 << 256) - 1):064x}"


def _addr(address: str) -> str:
    return address.lower().replace("0x", "").rjust(64, "0")


def _word_of(value: int) -> int:
    return value & ((1 << 256) - 1)


def make_range_response(rows: list[dict]) -> str:
    """Собираю ответ userRanges: (rows[], stamp) — как в ABI."""
    body = [_w(len(rows))]
    for row in rows:
        for name, _kind in RANGE_FIELDS:
            value = row[name]
            if isinstance(value, str):
                body.append(_addr(value))
            else:
                body.append(_w(value))
    # шапка: смещение на rows, смещение на stamp, затем сами rows
    return "0x" + _w(64) + _w((2 + len(body)) * 32) + "".join(body)


ROW = {
    "rangeId": 12345, "keyVerified": 1, "currency0": ETH, "currency1": USDG,
    "fee": 450, "tickSpacing": 10, "hooks": HOOK,
    "tickLower": -208300, "tickUpper": -201360, "shares": 1000, "staked": 0,
    "claimable0": 500, "claimable1": 700, "totalShares": 1000, "totalStaked": 0,
    "claimFeeBps": 1000, "claimPaused": 0, "settling": 0,
    "sqrtPriceX96": 2 ** 96, "tick": -203371, "inRange": 1,
    "ticksToLower": 4929, "ticksToUpper": 2011,
    "poolLiquidity": 5000, "shareOfActiveE18": 10 ** 16,
    "amount0": 10 ** 18, "amount1": 10 ** 6,
}

META = {
    "pool_id": "0xbac3aa3b91584a53a579b3c999a56756e954e59247e497bad1d25a4334bde551",
    "range_id": "0x" + f"{12345:064x}",
    "netCapitalUsd": "200.0",
    "claimedFeesUsd": "1.0",
    "openedAt": 1_700_000_000,
}

TOKENS = {
    ETH: {"symbol": "ETH", "decimals": 18},
    USDG: {"symbol": "USDG", "decimals": 6},
}


class SignedTest(unittest.TestCase):
    def test_negative_int24_loses_the_sign_extension(self):
        self.assertEqual(_signed(_word_of(-203371), 24), -203371)

    def test_positive_int24_untouched(self):
        self.assertEqual(_signed(4929, 24), 4929)


class EncodeUserRangesTest(unittest.TestCase):
    def test_layout(self):
        data = encode_user_ranges(HOOK, OWNER, [7, 9])
        self.assertTrue(data.startswith(SEL_USER_RANGES))
        rest = data[len(SEL_USER_RANGES):]
        self.assertEqual(rest[0:64], _addr(HOOK))
        self.assertEqual(rest[64:128], _addr(OWNER))
        self.assertEqual(int(rest[128:192], 16), 96)   # смещение на массив
        self.assertEqual(int(rest[192:256], 16), 2)    # длина массива
        self.assertEqual(int(rest[256:320], 16), 7)
        self.assertEqual(int(rest[320:384], 16), 9)

    def test_empty_ids_still_encoded(self):
        data = encode_user_ranges(HOOK, OWNER, [])
        self.assertTrue(data.startswith(SEL_USER_RANGES))


class EncodeTokenStatesTest(unittest.TestCase):
    def test_layout(self):
        data = encode_token_states([ETH, USDG])
        self.assertTrue(data.startswith(SEL_TOKEN_STATES))
        rest = data[len(SEL_TOKEN_STATES):]
        self.assertEqual(int(rest[0:64], 16), 32)
        self.assertEqual(int(rest[64:128], 16), 2)
        self.assertEqual(rest[128:192], _addr(ETH))
        self.assertEqual(rest[192:256], _addr(USDG))


class DecodeUserRangesTest(unittest.TestCase):
    def test_row_is_read_back(self):
        rows = decode_user_ranges(make_range_response([ROW]))
        self.assertEqual(len(rows), 1)
        got = rows[0]
        self.assertEqual(got["rangeId"], 12345)
        self.assertEqual(got["tickLower"], -208300)
        self.assertEqual(got["tick"], -203371)
        self.assertTrue(got["inRange"])
        self.assertEqual(got["currency1"], USDG)
        self.assertEqual(got["claimable1"], 700)
        self.assertEqual(got["shareOfActiveE18"], 10 ** 16)

    def test_several_rows_keep_order(self):
        second = dict(ROW, rangeId=99, inRange=0, shares=0)
        rows = decode_user_ranges(make_range_response([ROW, second]))
        self.assertEqual([r["rangeId"] for r in rows], [12345, 99])
        self.assertFalse(rows[1]["inRange"])


class DecodeTokenStatesTest(unittest.TestCase):
    def test_symbol_and_decimals(self):
        # (states[], stamp): один токен, строка symbol динамическая
        symbol = b"USDG"
        body = [_w(1), _w(32)]                       # длина массива, смещение на кортеж
        body += [_addr(USDG), _w(0), _w(6), _w(1), _w(0), _w(0), _w(0), _w(8 * 32)]
        body += [_w(len(symbol)), symbol.hex().ljust(64, "0")]
        payload = "0x" + _w(64) + _w((2 + len(body)) * 32) + "".join(body)
        states = decode_token_states(payload)
        self.assertEqual(len(states), 1)
        self.assertEqual(states[0]["symbol"], "USDG")
        self.assertEqual(states[0]["decimals"], 6)
        self.assertEqual(states[0]["token"], USDG)


class ValueTest(unittest.TestCase):
    def test_raw_price_of_one_gives_sum_over_quote_decimals(self):
        # sqrtPriceX96 = 2**96 → сырая цена 1: 1 сырая единица token0 = 1 сырая token1
        row = {"sqrtPriceX96": 2 ** 96}
        self.assertAlmostEqual(value_in_quote(row, 10 ** 6, 10 ** 6, 6), 2.0, places=12)

    def test_price_scales_token0(self):
        row = {"sqrtPriceX96": 2 ** 96 * 2}  # сырая цена 4
        self.assertAlmostEqual(value_in_quote(row, 10 ** 6, 0, 6), 4.0, places=12)

    def test_human_price_of_one_eth_in_usdg(self):
        # 1 ETH = 1 USDG: sqrtP = 2**96 * 10**(-6) при 18 и 6 знаках
        row = {"sqrtPriceX96": int(2 ** 96 * 10 ** -6)}
        self.assertAlmostEqual(value_in_quote(row, 10 ** 18, 5 * 10 ** 6, 6), 6.0, places=6)


class BuildPositionTest(unittest.TestCase):
    def _row(self, **kw):
        base = dict(ROW)
        base.update(kw)
        return base

    def test_in_range_position(self):
        got = build_position(META, self._row(), TOKENS, now=1_700_086_400)
        self.assertEqual(got["status"], "в диапазоне")
        self.assertTrue(got["in_range"])
        self.assertEqual(got["pair"], "ETH/USDG")
        self.assertAlmostEqual(got["capital_usd"], 200.0, places=6)
        # накоплено: 500 сырых единиц token0 + 700 сырых token1 при сырой цене 1,
        # знаков у котировки 6 → (500 + 700) / 1e6
        self.assertAlmostEqual(got["unclaimed_usd"], 0.0012, places=9)
        self.assertAlmostEqual(got["fees_usd"], 1.0012, places=9)
        self.assertIsNotNone(got["apr_pct"])

    def test_out_of_range_is_marked(self):
        got = build_position(META, self._row(inRange=0), TOKENS, now=1_700_086_400)
        self.assertEqual(got["status"], "вне диапазона")
        self.assertFalse(got["in_range"])

    def test_empty_range_is_closed(self):
        got = build_position(META, self._row(shares=0, claimable0=0, claimable1=0), TOKENS,
                             now=1_700_086_400)
        self.assertEqual(got["status"], "закрыта")

    def test_apr_is_lifetime_not_last_day(self):
        # ровно год и ровно удвоенный капитал комиссиями → 100%
        meta = dict(META, claimedFeesUsd="200.0", netCapitalUsd="200.0", openedAt=1_700_000_000)
        row = self._row(claimable0=0, claimable1=0)
        got = build_position(meta, row, TOKENS, now=1_700_000_000 + 365 * 86400)
        self.assertAlmostEqual(got["apr_pct"], 100.0, places=6)

    def test_zero_capital_gives_no_apr(self):
        meta = dict(META, netCapitalUsd="0")
        got = build_position(meta, self._row(), TOKENS, now=1_700_086_400)
        self.assertIsNone(got["apr_pct"])


class SummarizeTest(unittest.TestCase):
    LIVE = {"status": "в диапазоне", "capital_usd": 100.0, "fees_usd": 1.0,
            "days": 365.0, "in_range": True}
    CLOSED = {"status": "закрыта", "capital_usd": 500.0, "fees_usd": 50.0,
              "days": 365.0, "in_range": False}

    def test_closed_positions_are_not_counted(self):
        got = summarize([self.LIVE, self.CLOSED])
        self.assertEqual(got["capital_usd"], 100.0)
        self.assertEqual(got["fees_usd"], 1.0)
        self.assertAlmostEqual(got["apr_pct"], 1.0, places=6)
        self.assertEqual(got["in_range_count"], 1)

    def test_closed_positions_go_to_their_own_list(self):
        got = summarize([self.LIVE, self.CLOSED])
        self.assertEqual(got["live"], [self.LIVE])
        self.assertEqual(got["closed"], [self.CLOSED])

    def test_empty_is_zero_not_crash(self):
        got = summarize([])
        self.assertEqual(got["capital_usd"], 0.0)
        self.assertIsNone(got["apr_pct"])
        self.assertEqual(got["live"], [])
        self.assertEqual(got["closed"], [])


if __name__ == "__main__":
    unittest.main()
