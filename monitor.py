"""Read-only CKB Pudge faucet Prometheus exporter. Python standard library only."""
from functools import partial
import json
import logging
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

ASSETS = ("ckb", "cwbtc")
STATES = ("queued", "batched", "broadcast")
UNIT = 100_000_000
SIGHASH = "0x9bd7e06f3ecf4be0f2fcd2188b23f1b9fcc88e5d4b65a8637b17723bbda3cce8"
CWBTC = {
    "code_hash": "0x25c29dc317811a6f6f3985a7a9ebc4838bd388d19d0feeecf0bcd60f6c0975bb",
    "hash_type": "type",
    "args": "0x9a1086531ed6dc69e0bd44cef5278e03faf3015b31aff60b08fb87663ce8507100000000",
}
GENESIS = "0x10639e0895502b5688a6be8cf69460d76541bfa4821629d86d62ba0aae3f9606"
BASE = os.getenv("FAUCET_URL", "http://ckb-faucet.ckb-faucet.svc:3000").rstrip("/")
STATS = os.getenv("STATS_URL", "").strip()
RPC = os.getenv("FAUCET_PUDGE_RPC", "")
INDEXER = os.getenv("FAUCET_PUDGE_INDEXER") or RPC
PREFIX = "ckb_faucet_"


def lock(address):
    """Decode RFC 0021 testnet short or full addresses for the Faucet single-sig lock."""
    if not address.startswith("ckt1") or len(address) not in (46, 97):
        raise ValueError("expected a testnet single-sig address")
    digits = ["qpzry9x8gf2tvdw0s3jn54khce6mua7l".index(c) for c in address[4:]]
    check = 1
    hrp = list(map(ord, "ckt"))
    for digit in [c >> 5 for c in hrp] + [0] + [c & 31 for c in hrp] + digits:
        top = check >> 25
        check = ((check & 0x1ffffff) << 5) ^ digit
        for i, g in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            if top >> i & 1:
                check ^= g
    # 22-byte short payload (Bech32) or 54-byte full payload (Bech32m).
    if len(address) == 46:
        prefix = bytes([0x01, 0x00])
        checksum = 1
    else:
        prefix = bytes([0x00]) + bytes.fromhex(SIGHASH[2:]) + bytes([0x01])
        checksum = 0x2BC830A3
    if check != checksum:
        raise ValueError("invalid address checksum")

    data = 0
    for digit in digits[:-6]:
        data = (data << 5) | digit
    padding = (len(digits) - 6) * 5 % 8
    if data & ((1 << padding) - 1):
        raise ValueError("nonzero address padding")
    payload = (data >> padding).to_bytes(len(prefix) + 20, "big")
    if not payload.startswith(prefix):
        raise ValueError("unsupported faucet lock")
    return dict(code_hash=SIGHASH, hash_type="type", args="0x" + payload[-20:].hex())


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(url, body=None):
    req = Request(url, None if body is None else json.dumps(body).encode(),
                  {"Content-Type": "application/json", "User-Agent": "ckb-faucet-monitor/1"})
    try:
        response = build_opener(NoRedirect()).open(req, timeout=4)
    except HTTPError as err:
        response = err
    with response:
        raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("oversized response")
        return response.status, raw


def rpc(url, method, params):
    code, raw = request(url, dict(jsonrpc="2.0", id=1, method=method, params=params))
    data = json.loads(raw)
    if code != 200 or data.get("error") or data.get("id") != 1 or data.get("result") is None:
        raise ValueError(method + " failed")
    return data["result"]


def node():
    if rpc(RPC, "get_block_hash", ["0x0"]) != GENESIS:
        raise ValueError("wrong network")
    tip = int(rpc(RPC, "get_tip_block_number", []), 16)
    return {"rpc_tip_height": tip}


def indexer():
    tip = int(rpc(INDEXER, "get_indexer_tip", [])["block_number"], 16)
    return {"indexer_tip_height": tip}


def chain():
    heights = {}

    def sample(key, fn):
        value = fn()
        heights[key] = next(iter(value.values()))
        return value

    collect("rpc", partial(sample, "rpc", node), "")
    collect("indexer", partial(sample, "indexer", indexer), "")
    if len(heights) != 2:
        raise ValueError("height unavailable")
    return {"indexer_lag_blocks": max(0, heights["rpc"] - heights["indexer"])}


def balance(script):
    search = dict(script=script, script_type="lock", script_search_mode="exact", with_data=True)
    cursor = None
    seen = set()
    capacity = plain = tokens = 0
    deadline = time.monotonic() + 45
    for _ in range(1000):
        if time.monotonic() > deadline:
            raise TimeoutError("wallet scan timeout")
        params = [search, "asc", "0x64"] + ([cursor] if cursor else [])
        page = rpc(INDEXER, "get_cells", params)
        cells = page["objects"]
        if not isinstance(cells, list):
            raise ValueError("invalid cells")
        if not cells:
            return {"ckb_balance": capacity / UNIT, "plain_ckb_balance": plain / UNIT,
                    "cwbtc_balance": tokens / UNIT}
        for cell in cells:
            out = cell["output"]
            if out["lock"] != script:
                raise ValueError("unexpected lock")
            cap = int(out["capacity"], 16)
            capacity += cap
            raw = cell["output_data"]
            if out["type"] is None and raw == "0x":
                plain += cap
            if out["type"] == CWBTC:
                if len(raw) != 34 or not raw.startswith("0x"):
                    raise ValueError("bad cWBTC cell")
                tokens += int.from_bytes(bytes.fromhex(raw[2:]), "little")
        if not page["last_cursor"] or page["last_cursor"] in seen:
            raise ValueError("stalled pagination")
        cursor = page["last_cursor"]
        seen.add(cursor)
    raise ValueError("page limit")


def number(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError("invalid number")
    return value


def fresh(record, ttl, now):
    stamp = number(record["updated_at"])
    if not -15 <= now - stamp <= ttl:
        raise ValueError("stale snapshot")
    return stamp


def queue(record, now):
    stamp = fresh(record, 60, now)
    result = {"queue_snapshot_timestamp_seconds": stamp}
    for asset in ASSETS:
        for state in STATES:
            item = record["claims"][asset][state]
            n = number(item["count"])
            oldest = number(item["oldest_at"])
            if n and not 0 < oldest <= stamp:
                raise ValueError("invalid claim timestamp")
            labels = f'asset="{asset}",state="{state}"'
            result['requests{' + labels + '}'] = n
            result['oldest_request_seconds{' + labels + '}'] = max(0, now - oldest) if n else 0
    return result


def stats():
    snapshot = {}
    try:
        status, raw = request(STATS)
        data = json.loads(raw)
        if status != 200 or data["version"] != 1 or "queue" not in data:
            raise ValueError("invalid stats endpoint")
        snapshot = data
        return {"stats_http_status": status}
    finally:
        # Never turn a failed HTTP fetch into an empty queue.
        now = int(time.time())
        collect("queue", lambda: queue(snapshot["queue"], now), "")


PROBES = {
    "home": ("/", 200, None),
    "health": ("/healthz", 200, None),
    "config": ("/api/config", 200, None),
    "history": ("/api/claims/history?limit=1", 200, None),
    "submit": ("/api/claims", 400, dict(asset="invalid", address="", amount=0, request_id="")),
}


def claim_valid(item):
    return (type(item.get("id")) is int and item["id"] > 0
            and item.get("asset") in ASSETS
            and item.get("status") in (*STATES, "confirmed", "failed"))


def probe(name, base, local=False, latest=None):
    if name == "lookup":
        path, expected, body = (f"/api/claims/{latest[0]}" if latest else "/api/claims/-1",
                                200 if latest else 404, None)
    else:
        path, expected, body = PROBES[name]
    start = time.monotonic()
    status, ok = 0, False
    try:
        status, raw = request(base + path, body)
        if status == expected:
            if name == "home":
                ok = b"<html" in raw.lower()
            else:
                obj = json.loads(raw)
                if name == "config":
                    ok = (obj["mode"] == "pudge-real" and obj["network"] == "ckb_testnet"
                          and set(ASSETS).issubset(obj["assets"]))
                elif name == "health":
                    ok = obj["status"] == "ok"
                elif name == "history":
                    rows = obj["items"]
                    ok = (isinstance(rows, list) and len(rows) <= 1 and "next_before" in obj
                          and (not rows or claim_valid(rows[0])))
                    if ok and rows and latest is not None:
                        latest.append(rows[0]["id"])
                elif name == "lookup":
                    ok = ((claim_valid(obj) and obj["id"] == latest[0]) if latest
                          else obj["error"] == "not_found")
                else:
                    detail = obj.get("detail", "")
                    ok = (obj["error"] == "invalid_request" and
                          (detail == "invalid asset: invalid" or
                           (local and detail == "missing or invalid X-Forwarded-For")))
    except Exception as exc:
        logging.warning("probe %s: %s", name, type(exc).__name__)
    return {"probe_success": int(ok), "probe_http_status": status,
            "probe_duration_seconds": round(time.monotonic() - start, 5)}


cache = {}
mutex = threading.Lock()


def collect(name, fn, labels):
    try:
        values = fn()
        success = 1
    except Exception as exc:
        logging.warning("collector %s: %s", name, type(exc).__name__)
        values, success = {}, 0
    lines = [f'{PREFIX}collector_success{{collector="{name}"}} {success}',
             f'{PREFIX}collector_timestamp_seconds{{collector="{name}"}} {int(time.time())}']
    lines.extend(f"{PREFIX}{key}{labels} {v}" for key, v in values.items())
    with mutex:
        cache[name] = lines


def loop(name, fn, labels="", interval=30):
    while True:
        collect(name, fn, labels)
        time.sleep(interval)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/metrics":
            with mutex:
                data = "".join(line + "\n" for lines in cache.values() for line in lines).encode()
        elif self.path == "/healthz":
            data = b"ok\n"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def history_and_lookup(target, base):
    # IDs never enter logs, cache labels, or metrics. Avoid routine 404s on active faucets.
    latest = []
    for route in ("history", "lookup"):
        labels = f'{{target="{target}",route="{route}"}}'
        collect(target + "_" + route, partial(probe, route, base, latest=latest), labels)
    return {}


def main():
    jobs = [("node", chain)]
    cache["settings"] = [f"{PREFIX}stats_enabled {int(bool(STATS))}"]
    if STATS:
        jobs.append(("stats", stats, "", 15))
    for asset in ASSETS:
        # A bad wallet address must not prevent API and queue monitoring.
        address = os.getenv(asset.upper() + "_ADDRESS", "")
        jobs.append(("wallet_" + asset, lambda addr=address: balance(lock(addr)),
                     f'{{wallet="{asset}"}}', 60))
    for target, base in [("local", BASE), ("public", os.getenv("PUBLIC_URL", "").rstrip("/"))]:
        if base:
            jobs.append((target + "_claims", partial(history_and_lookup, target, base)))
            for name in PROBES:
                if name == "history":
                    continue
                jobs.append((target + "_" + name, partial(probe, name, base, target == "local"),
                             f'{{target="{target}",route="{name}"}}', 60 if name == "submit" else 30))
    for job in jobs:
        threading.Thread(target=loop, args=job, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 9108), Handler).serve_forever()


if __name__ == "__main__":
    main()
