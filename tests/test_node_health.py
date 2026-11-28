import unittest

from node_health import human_bytes, parse_network_totals


class NodeHealthTests(unittest.TestCase):

    def test_rpc_rejects_invalid_envelope_and_missing_result(self):
        import json
        from unittest.mock import MagicMock, patch
        import node_health
        for body, message in (
            ({"jsonrpc": "1.0", "id": 1, "result": "0x1"}, "envelope"),
            ({"jsonrpc": "2.0", "id": 1}, "missing result"),
        ):
            response = MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(body).encode()
            with patch.object(node_health.request, "urlopen", return_value=response):
                with self.subTest(body=body), self.assertRaisesRegex(RuntimeError, message):
                    node_health.rpc_call("https://rpc.invalid", "eth_chainId", [], 2)

    def test_rpc_error_output_omits_untrusted_data_and_is_bounded(self):
        import json
        from unittest.mock import MagicMock, patch
        import node_health
        body = {"jsonrpc": "2.0", "id": 1, "error": {
            "code": -32000, "message": "provider failed", "data": "sensitive payload"
        }}
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(body).encode()
        with patch.object(node_health.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "JSON-RPC error -32000: provider failed") as caught:
                node_health.rpc_call("https://rpc.invalid", "eth_chainId", [], 2)
        self.assertNotIn("sensitive payload", str(caught.exception))

    def test_rpc_error_message_is_truncated(self):
        import json
        from unittest.mock import MagicMock, patch
        import node_health
        body = {"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "x" * 1000}}
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(body).encode()
        with patch.object(node_health.request, "urlopen", return_value=response):
            with self.assertRaises(RuntimeError) as caught:
                node_health.rpc_call("https://rpc.invalid", "eth_chainId", [], 2)
        self.assertLessEqual(len(str(caught.exception).split(": ", 1)[1]), 512)

    def test_rpc_rejects_oversized_response(self):
        from unittest.mock import MagicMock, patch
        import node_health
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"x" * (node_health.MAX_RESPONSE_BYTES + 1)
        with patch.object(node_health.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "1 MiB safety limit"):
                node_health.rpc_call("https://rpc.invalid", "eth_chainId", [], 2)

    def test_rpc_reports_invalid_json_and_encoding(self):
        from unittest.mock import MagicMock, patch
        import node_health
        for raw in (b"not-json", b"\\xff"):
            response = MagicMock()
            response.__enter__.return_value.read.return_value = raw
            with patch.object(node_health.request, "urlopen", return_value=response):
                with self.subTest(raw=raw), self.assertRaisesRegex(RuntimeError, "invalid JSON"):
                    node_health.rpc_call("https://rpc.invalid", "eth_chainId", [], 2)

    def test_rpc_rejects_unsafe_urls_and_timeouts(self):
        import node_health
        for url in (
            "file:///tmp/rpc",
            "https://user:secret@rpc.invalid",
            "https://rpc.invalid:99999",
            "https://rpc.invalid/#fragment",
            "https://bad host/rpc",
            "https://[invalid-ipv6/rpc",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "RPC URL"):
                node_health.rpc_call(url, "eth_chainId", [], 2)
        for timeout in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, "timeout"):
                node_health.rpc_call("https://rpc.invalid", "eth_chainId", [], timeout)

    def test_rpc_quantity_requires_canonical_hex(self):
        import node_health
        self.assertEqual(node_health.parse_quantity("0x10", "block"), 16)
        for value in ("0x", "0x00", "10", "0xgg", 1, None):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "quantity"):
                node_health.parse_quantity(value, "block")

    def test_safe_rpc_endpoint_redacts_path_and_query(self):
        import node_health
        self.assertEqual(
            node_health.safe_rpc_endpoint("https://rpc.example/secret/path?token=abc"),
            "https://rpc.example/",
        )

    def test_rpc_health_redacts_endpoint_from_errors(self):
        from unittest.mock import patch
        import node_health
        endpoint = "https://rpc.example/private/path?token=secret"
        with patch.object(node_health, "rpc_call", side_effect=RuntimeError(endpoint)):
            result = node_health.rpc_health(endpoint, 2)
        self.assertFalse(result["healthy"])
        self.assertNotIn("secret", result["error"])
        self.assertIn("https://rpc.example/", result["error"])

    def test_rpc_health_handles_malformed_ipv6_without_raising(self):
        import node_health
        result = node_health.rpc_health("https://[invalid-ipv6/rpc", 2)
        self.assertFalse(result["healthy"])
        self.assertEqual(result["error"], "RPC URL is malformed")
        self.assertNotIn("invalid-ipv6", result["error"])

    def test_human_bytes_uses_binary_units(self):
        self.assertEqual(human_bytes(1024), "1.00 KiB")
        self.assertEqual(human_bytes(1024 ** 2), "1.00 MiB")
        self.assertEqual(human_bytes(0), "0.00 B")

    def test_network_totals_sum_receive_and_transmit_counters(self):
        sample = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
  eth0: 100 2 0 0 0 0 0 0 200 3 0 0 0 0 0 0
    lo:  50 1 0 0 0 0 0 0  75 1 0 0 0 0 0 0
"""
        self.assertEqual(parse_network_totals(sample), (150, 275))

    def test_network_parser_ignores_short_malformed_rows(self):
        sample = "header\nheader\nlo: 1 2\n"
        self.assertEqual(parse_network_totals(sample), (0, 0))

    def test_network_parser_skips_non_numeric_and_negative_counters(self):
        sample = """header
header
eth0: nope 2 0 0 0 0 0 0 200 3
eth1: 100 2 0 0 0 0 0 0 invalid 3
eth2: -1 2 0 0 0 0 0 0 200 3
eth3: 50 2 0 0 0 0 0 0 75 3
"""
        self.assertEqual(parse_network_totals(sample), (50, 75))


if __name__ == "__main__":
    unittest.main()
