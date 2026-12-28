import json
import time
import unittest
from unittest.mock import patch

import monitor as m


class TestMonitor(unittest.TestCase):
    @patch.object(m, "BASE", "http://internal")
    @patch.object(m, "STATS", "http://internal/api/stats")
    @patch.dict(m.os.environ, PUBLIC_URL="https://public/")
    @patch("monitor.request")
    def test_probe_scope(self, request):
        jobs = {job[0]: job[1:] for job in m.build_jobs()}
        self.assertEqual({k for k in jobs if k.startswith("local_")}, {"local_health"})
        self.assertEqual(jobs["local_health"][1:], ('{target="local",route="health"}', 30))
        self.assertEqual(jobs["stats"], (m.stats, "", 15))
        self.assertEqual(jobs["public_submit"][-1], 60)
        request.return_value = 200, json.dumps(dict(status="ok", items=[], next_before=None,
                                                   mode="pudge-real", network="ckb_testnet", assets=m.ASSETS))
        for key, job in jobs.items():
            if key.startswith(("local_", "public_")):
                job[0]()
        self.assertCountEqual([c.args[0] for c in request.call_args_list], [
            "http://internal/healthz", "https://public/", "https://public/healthz",
            "https://public/api/config", "https://public/api/claims",
            "https://public/api/claims/history?limit=1", "https://public/api/claims/-1",
        ])

    @patch.dict(m.os.environ, PUBLIC_URL="")
    @patch.object(m, "STATS", "")
    @patch.object(m, "BASE", "http://internal")
    def test_optional_checks_disabled(self):
        self.assertEqual({job[0] for job in m.build_jobs()},
                         {"node", "wallet_ckb", "wallet_cwbtc", "local_health"})

    def test_address(self):
        # Generated test vector for a zero payload.
        addr = "ckt1qyqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqu0ensu"
        self.assertEqual(m.lock(addr)["args"], "0x" + "00" * 20)
        with self.assertRaises(ValueError):
            m.lock(addr[:-1] + "x")

    @patch("monitor.rpc")
    def test_same_wallet_both_formats(self, rpc):
        # RFC 0021 single-sig examples re-encoded for testnet.
        short = "ckt1qyqt8xaupvm8837nv3gtc9x0ekkj64vud3jq5t63cs"
        full = "ckt1qzda0cr08m85hc8jlnfp3zer7xulejywt49kt2rr0vthywaa50xwsqdnnw7qkdnnclfkg59uzn8umtfd2kwxceqgutnjd"
        script = dict(code_hash=m.SIGHASH, hash_type="type", args="0xb39bbc0b3673c7d36450bc14cfcdad2d559c6c64")
        cells = [
            dict(output=dict(lock=script, capacity=hex(200 * m.UNIT), type=None), output_data="0x"),
            dict(output=dict(lock=script, capacity=hex(150 * m.UNIT), type=m.CWBTC),
                 output_data="0x" + (3 * m.UNIT).to_bytes(16, "little").hex()),
        ]
        rpc.side_effect = [dict(objects=cells, last_cursor="0x01"), dict(objects=[])] * 2
        for address in (short, full):
            self.assertEqual(m.lock(address), script)
            self.assertEqual(m.balance(m.lock(address)),
                             dict(ckb_balance=350, plain_ckb_balance=200, cwbtc_balance=3))
        self.assertEqual(rpc.call_args_list[:2], rpc.call_args_list[2:])

    def test_reject_invalid_full_addresses(self):
        base = "qzda0cr08m85hc8jlnfp3zer7xulejywt49kt2rr0vthywaa50xwsqdnnw7qkdnnclfkg59uzn8umtfd2kwxceq"
        for address in (
            "ckb1" + base + "xwquc4",  # mainnet
            "ckt1" + base + "gutnjq",  # corrupted checksum
            "ckt1" + base + "aqmlh0",  # Bech32 instead of Bech32m
            "ckt1" + base[:-1] + "p42lx0l",  # nonzero padding with valid checksum
            "ckt1qzq" + base[3:] + "edd9xp",  # different lock code hash
            "ckt1" + base,
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                m.lock(address)

    @patch("monitor.request")
    def test_stats(self, request):
        now = int(time.time())
        claims = {a: {s: dict(count=0, oldest_at=0) for s in m.STATES} for a in m.ASSETS}
        claims["ckb"]["queued"] = dict(count=2, oldest_at=now - 90)
        data = dict(version=1, queue=dict(updated_at=now, claims=claims))
        request.return_value = 200, json.dumps(data)
        self.assertEqual(m.stats(), {"stats_http_status": 200})
        request.assert_called_once_with(m.STATS)
        self.assertIn('ckb_faucet_requests{asset="ckb",state="queued"} 2', m.cache["queue"])
        data["queue"]["updated_at"] -= 100
        request.return_value = 200, json.dumps(data)
        m.stats()
        self.assertEqual(len(m.cache["queue"]), 2)

    @patch("monitor.rpc", return_value={"objects": []})
    def test_empty_wallet(self, rpc):
        self.assertEqual(m.balance({}), dict(ckb_balance=0, plain_ckb_balance=0, cwbtc_balance=0))
        rpc.assert_called_once()
        self.assertEqual(rpc.call_args.args[1], "get_cells")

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
                "history": json.dumps(dict(items=[], next_before=None)),
                "submit": json.dumps(dict(error="invalid_request", detail="invalid asset: invalid"))
            }[name]
            self.assertEqual(m.probe(name, "http://localhost")["probe_success"], 1)
            request.return_value = 503, b""
            self.assertEqual(m.probe(name, "http://localhost")["probe_success"], 0)
        self.assertNotIn(m.PROBES["submit"][2]["asset"], m.ASSETS)
        request.return_value = 400, json.dumps(dict(error="invalid_request", detail="missing or invalid X-Forwarded-For"))
        self.assertEqual(m.probe("submit", "")["probe_success"], 0)

    @patch("monitor.request", side_effect=TimeoutError)
    def test_no_false_zero(self, request):
        m.collect("stats", m.stats, "")
        for key in ("queue", "stats"):
            self.assertIn('collector_success{collector="' + key + '"} 0', m.cache[key][0])
            self.assertEqual(len(m.cache[key]), 2)

    @patch("monitor.request")
    def test_history_drives_lookup(self, request):
        claim = dict(id=78594, asset="ckb", status="queued", address="not-for-metrics")
        request.side_effect = [
            (200, json.dumps(dict(items=[claim], next_before=78594))),
            (200, json.dumps(dict(claim, status="confirmed"))),
        ]
        m.history_and_lookup("public", "https://example.org")
        self.assertEqual(request.call_args.args[0], "https://example.org/api/claims/78594")
        for key in ["public_history", "public_lookup"]:
            result = "\n".join(m.cache[key])
            self.assertRegex(result, r'probe_success\{.*\} 1')
            self.assertNotIn("78594", result)
            self.assertNotIn("not-for-metrics", result)

    @patch("monitor.request")
    def test_empty_and_invalid_history(self, request):
        request.side_effect = [(200, b'{"items":[],"next_before":null}'),
                               (404, b'{"error":"not_found"}')]
        m.history_and_lookup("public", "http://example")
        self.assertEqual(request.call_args.args[0], "http://example/api/claims/-1")
        self.assertIn('ckb_faucet_probe_success{target="public",route="lookup"} 1',
                      m.cache["public_lookup"])
        request.side_effect = None
        request.return_value = 200, b'{"items":[{"id":"../x"}],"next_before":null}'
        self.assertEqual(m.probe("history", "")["probe_success"], 0)
        request.return_value = 200, b'{"id":2,"asset":"ckb","status":"confirmed"}'
        self.assertEqual(m.probe("lookup", "", latest=[1])["probe_success"], 0)

    @patch("monitor.rpc")
    def test_tip_and_network(self, rpc):
        rpc.side_effect = [m.GENESIS, "0x80", {"block_number": "0x7a"}]
        self.assertEqual(m.chain()["indexer_lag_blocks"], 6)
        self.assertIn("ckb_faucet_rpc_tip_height 128", m.cache["rpc"])
        self.assertIn("ckb_faucet_indexer_tip_height 122", m.cache["indexer"])
        rpc.side_effect = ["wrong-chain", {"block_number": "0x7a"}]
        with self.assertRaises(ValueError):
            m.chain()
        self.assertIn('ckb_faucet_collector_success{collector="rpc"} 0', m.cache["rpc"])
        self.assertIn('ckb_faucet_collector_success{collector="indexer"} 1', m.cache["indexer"])

    def test_stats_null_and_clock_skew(self):
        with self.assertRaises(ValueError):
            m.fresh({"updated_at": 120}, 60, 100)
        with patch("monitor.request", return_value=(200, '{"version":1,"queue":null}')):
            m.stats()
            self.assertIn('ckb_faucet_collector_success{collector="queue"} 0', m.cache["queue"])
            self.assertEqual(len(m.cache["queue"]), 2)
