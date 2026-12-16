import json
import time
import unittest
from unittest.mock import patch

import monitor as m


class TestMonitor(unittest.TestCase):
    def test_address(self):
        # Generated test vector for a zero payload.
        addr = "ckt1qyqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqu0ensu"
        self.assertEqual(m.lock(addr)["args"], "0x" + "00" * 20)
        with self.assertRaises(ValueError):
            m.lock(addr[:-1] + "x")

    @patch("monitor.request")
    def test_stats(self, request):
        now = int(time.time())
        claims = {a: {s: dict(count=0, oldest_at=0) for s in m.STATES} for a in m.ASSETS}
        claims["ckb"]["queued"] = dict(count=2, oldest_at=now - 90)
        wallet = dict(updated_at=now, available_capacity_shannons=200*m.UNIT,
                      available_plain_shannons=50*m.UNIT, available_token_base="12300000000",
                      available_cells=2, unconfirmed_cells=1, in_flight_cells=1,
                      max_fundable_queued_claims=1)
        data = dict(version=1, sender_enabled=True, queue=dict(updated_at=now, claims=claims),
                    wallets=dict(ckb=None, cwbtc=wallet))
        request.return_value = 200, json.dumps(data)
        self.assertEqual(m.stats(), {"sender_enabled": 1})
        request.assert_called_once_with(m.STATS)
        self.assertIn('ckb_faucet_requests{asset="ckb",state="queued"} 2', m.cache["queue"])
        self.assertIn('ckb_faucet_available_cwbtc_balance{wallet="cwbtc"} 123.0',
                      m.cache["inventory_cwbtc"])
        self.assertEqual(len(m.cache["inventory_ckb"]), 2)
        data["queue"]["updated_at"] -= 100
        request.return_value = 200, json.dumps(data)
        m.stats()
        self.assertEqual(len(m.cache["queue"]), 2)
        self.assertEqual(m.inventory(wallet, now)["available_plain_ckb_balance"], 50)
        with self.assertRaises(ValueError):
            m.inventory(wallet, now + 200)

    @patch("monitor.rpc")
    def test_wallet_pages(self, rpc):
        def cell(kind, data):
            return dict(output=dict(lock={}, capacity=hex(100 * m.UNIT), type=kind), output_data=data)
        token = "0x" + (101 * m.UNIT).to_bytes(16, "little").hex()
        rpc.side_effect = [dict(objects=[cell(None, "0x"), cell({}, token)], last_cursor="0xab"),
                           dict(objects=[cell(m.CWBTC, token)], last_cursor="0xcd"), dict(objects=[])]
        self.assertEqual(m.balance({}), dict(ckb_balance=300, plain_ckb_balance=100, cwbtc_balance=101))
        self.assertEqual(rpc.call_args.args[2][-1], "0xcd")
        page = dict(objects=[cell(None, "0x")], last_cursor="0x01")
        rpc.side_effect = [page, page]
        with self.assertRaises(ValueError):
            m.balance({})

    @patch("monitor.request")
    def test_routes(self, request):
        for name, (path, code, body) in m.PROBES.items():
            request.return_value = code, {
                "home": b"<html>", "health": b'{"status":"ok"}',
                "config": b'{"mode":"pudge-real","network":"ckb_testnet","assets":["ckb","cwbtc"]}',
                "lookup": b'{"error":"not_found"}', "submit": b'{"error":"invalid_request"}'
            }[name]
            self.assertEqual(m.probe(name, "http://localhost")["probe_success"], 1)
            request.return_value = 503, b""
            self.assertEqual(m.probe(name, "http://localhost")["probe_success"], 0)
        self.assertNotIn(m.PROBES["submit"][2]["asset"], m.ASSETS)
        request.return_value = 400, json.dumps(dict(error="invalid_request", detail="missing X-Forwarded-For"))
        self.assertEqual(m.probe("submit", "", True)["probe_success"], 1)
        self.assertEqual(m.probe("submit", "")["probe_success"], 0)

    @patch("monitor.request", side_effect=TimeoutError)
    def test_no_false_zero(self, request):
        m.collect("stats", m.stats, "")
        for key in ("queue", "inventory_ckb", "inventory_cwbtc", "stats"):
            self.assertIn('collector_success{collector="' + key + '"} 0', m.cache[key][0])
            self.assertEqual(len(m.cache[key]), 2)
