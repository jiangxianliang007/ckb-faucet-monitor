import json
import sqlite3
import tempfile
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

    def test_wal(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + "/faucet.db"
            db = sqlite3.connect(path)
            self.addCleanup(db.close)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE claims(asset,status,created_at)")
            now = int(time.time())
            db.executemany("INSERT INTO claims VALUES(?,?,?)", [
                ("ckb", "queued", now - 85), ("ckb", "queued", now),
                ("cwbtc", "broadcast", now), ("ckb", "confirmed", 1)])
            db.commit()
            result = m.queue(path)
            db.close()
            self.assertEqual(result['requests{asset="ckb",state="queued"}'], 2)
            self.assertEqual(result['requests{asset="cwbtc",state="broadcast"}'], 1)
            self.assertGreaterEqual(result['oldest_request_seconds{asset="ckb",state="queued"}'], 85)
            self.assertEqual(sum(v for k,v in result.items() if k.startswith("requests")), 3)
            with self.assertRaises(sqlite3.Error):
                m.queue(path + ".missing")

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

    def test_no_false_zero(self):
        m.collect("queue", lambda: m.queue("/missing.db"), "")
        self.assertIn('collector_success{collector="queue"} 0', m.cache["queue"][0])
        self.assertEqual(len(m.cache["queue"]), 2)
