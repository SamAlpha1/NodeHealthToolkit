import unittest

from node_health import human_bytes, parse_network_totals


class NodeHealthTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
