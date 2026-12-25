"""Свежесть RPC-узлов: отставший узел не должен попадать в измерения."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from src import wallet

FRESH = "https://fresh.example.com"
STALE = "https://stale.example.com"


def head(timestamp: float) -> dict:
    return {"timestamp": hex(int(timestamp))}


class FreshnessTest(unittest.TestCase):
    def setUp(self):
        wallet._fresh_cache.clear()

    def test_block_age_counts_from_our_clock(self):
        with mock.patch.object(wallet, "_post", return_value=head(time.time() - 20)):
            self.assertAlmostEqual(wallet.node_tip_age(FRESH), 20, delta=2)

    def test_missing_header_is_an_error(self):
        with mock.patch.object(wallet, "_post", return_value={"number": "0x1"}):
            with self.assertRaises(RuntimeError):
                wallet.node_tip_age(FRESH)

    def test_old_block_means_not_fresh(self):
        with mock.patch.object(wallet, "_post",
                               return_value=head(time.time() - 2 * 86400)):
            fresh, note = wallet.node_is_fresh(STALE)
        self.assertFalse(fresh)
        self.assertIn("отстал", note)

    def test_young_block_is_fresh(self):
        with mock.patch.object(wallet, "_post", return_value=head(time.time() - 5)):
            fresh, note = wallet.node_is_fresh(FRESH)
        self.assertTrue(fresh)
        self.assertEqual(note, "")

    def test_unprobeable_node_is_used_but_flagged(self):
        """Не спросить заголовок — не доказательство старости: узел не блокируем."""
        with mock.patch.object(wallet, "_post", side_effect=OSError("нет связи")):
            fresh, note = wallet.node_is_fresh(STALE)
        self.assertTrue(fresh)
        self.assertIn("не проверить", note)

    def test_answer_is_cached_for_a_minute(self):
        with mock.patch.object(wallet, "_post",
                               return_value=head(time.time())) as probe:
            wallet.node_is_fresh(FRESH)
            wallet.node_is_fresh(FRESH)
            wallet.node_is_fresh(FRESH)
        self.assertEqual(probe.call_count, 1)

    def test_cache_expires(self):
        calls = []

        def probe(url, method, params, timeout):
            calls.append(method)
            return head(time.time())

        with mock.patch.object(wallet, "_post", side_effect=probe):
            wallet.node_is_fresh(FRESH)
            wallet._fresh_cache[FRESH] = (time.time() - wallet._FRESH_TTL_S - 1, True, "")
            wallet.node_is_fresh(FRESH)
        self.assertEqual(len(calls), 2)


class RpcGuardTest(unittest.TestCase):
    """Главное: ответ отставшего узла не возвращается наружу."""

    def setUp(self):
        wallet._fresh_cache.clear()

    def test_stale_node_data_is_never_returned(self):
        def post(url, method, params, timeout):
            if method == "eth_getBlockByNumber":
                return head(time.time() - 86400)          # блок суточной давности
            return "0xdeadbeef"

        with mock.patch.object(wallet, "_post", side_effect=post):
            with self.assertRaises(RuntimeError) as ctx:
                wallet._rpc([STALE], "eth_call", [{"to": "0x0", "data": "0x"}, "latest"])
        self.assertIn("отстал", str(ctx.exception))

    def test_fresh_node_is_used_after_a_stale_one(self):
        seen = []

        def post(url, method, params, timeout):
            seen.append((url, method))
            if method == "eth_getBlockByNumber":
                age = 86400 if url == STALE else 5
                return head(time.time() - age)
            return "0xresult"

        with mock.patch.object(wallet, "_post", side_effect=post):
            out = wallet._rpc([STALE, FRESH], "eth_call",
                              [{"to": "0x0", "data": "0x"}, "latest"])
        self.assertEqual(out, "0xresult")
        self.assertIn((FRESH, "eth_call"), seen)
        self.assertNotIn((STALE, "eth_call"), seen)       # отставший не опрошен

    def test_all_nodes_stale_is_an_error_not_a_number(self):
        with mock.patch.object(wallet, "_post",
                               return_value=head(time.time() - 3 * 86400)):
            with self.assertRaises(RuntimeError):
                wallet._rpc([STALE, "https://stale2.example.com"], "eth_call",
                            [{"to": "0x0", "data": "0x"}, "latest"])

    def test_error_message_names_the_endpoint(self):
        with mock.patch.object(wallet, "_post",
                               return_value=head(time.time() - 86400)):
            try:
                wallet._rpc([STALE], "eth_call", [{"to": "0x0", "data": "0x"}, "latest"])
            except RuntimeError as exc:
                self.assertIn("stale.example.com", str(exc))
            else:
                self.fail("должна была быть ошибка")


if __name__ == "__main__":
    unittest.main()
