"""Read-only CKB Pudge faucet Prometheus exporter. Python standard library only."""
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
    """Decode a Pudge short secp256k1-blake160 address (Bech32, index 0)."""
    if not address.startswith("ckt1") or len(address) != 46:
        raise ValueError("expected a lowercase short ckt address")
    digits = ["qpzry9x8gf2tvdw0s3jn54khce6mua7l".index(c) for c in address[4:]]
    check = 1
    hrp = list(map(ord, "ckt"))
    for digit in [c >> 5 for c in hrp] + [0] + [c & 31 for c in hrp] + digits:
        top = check >> 25
        check = ((check & 0x1ffffff) << 5) ^ digit
        for i, g in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            if top >> i & 1:
                check ^= g
    data = 0
    for digit in digits[:-6]:
        data = (data << 5) | digit
    if check != 1 or data & 15 or data >> 164 != 0x0100:
        raise ValueError("bad ckt checksum or unsupported lock")
    return dict(code_hash=SIGHASH, hash_type="type", args="0x" + (data >> 4).to_bytes(22, "big")[2:].hex())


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
    indexed = int(rpc(INDEXER, "get_indexer_tip", [])["block_number"], 16)
    return {"indexer_lag_blocks": max(0, tip - indexed)}


def balance(script):
    search = dict(script=script, script_type="lock", script_search_mode="exact", with_data=True)
    cursor = None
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
        if not page["last_cursor"] or page["last_cursor"] == cursor:
            raise ValueError("stalled pagination")
        cursor = page["last_cursor"]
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


def inventory(record, now):
    return {
        "inventory_snapshot_timestamp_seconds": fresh(record, 180, now),
        "available_ckb_balance": number(record["available_capacity_shannons"]) / UNIT,
        "available_plain_ckb_balance": number(record["available_plain_shannons"]) / UNIT,
        "available_cwbtc_balance": number(record["available_token_base"]) / UNIT,
        **{key: number(record[key]) for key in (
            "available_cells", "unconfirmed_cells", "in_flight_cells", "max_fundable_queued_claims"
        )},
    }


def stats():
    snapshot = {}
    try:
        status, raw = request(STATS)
        data = json.loads(raw)
        if status != 200 or data["version"] != 1 or type(data["sender_enabled"]) is not bool:
            raise ValueError("invalid stats endpoint")
        snapshot = data
        return {"sender_enabled": int(data["sender_enabled"])}
    finally:
        # Never turn a failed HTTP fetch into an empty queue or a zero wallet.
        now = int(time.time())
        collect("queue", lambda: queue(snapshot["queue"], now), "")
        for asset in ASSETS:
            collect("inventory_" + asset,
                    lambda a=asset: inventory(snapshot["wallets"][a], now),
                    f'{{wallet="{asset}"}}')


PROBES = {
    "home": ("/", 200, None),
    "health": ("/healthz", 200, None),
    "config": ("/api/config", 200, None),
    "lookup": ("/api/claims/-1", 404, None),
    "submit": ("/api/claims", 400, dict(asset="invalid", address="", amount=0, request_id="")),
}


def probe(name, base, local=False):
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
                elif name == "lookup":
                    ok = obj["error"] == "not_found"
                else:
                    ok = (obj["error"] == "invalid_request" and
                          (local or "forwarded-for" not in obj.get("detail", "").lower()))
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


def main():
    from functools import partial
    jobs = [("node", node)]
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
            for name in PROBES:
                jobs.append((target + "_" + name, partial(probe, name, base, target == "local"),
                             f'{{target="{target}",route="{name}"}}'))
    for job in jobs:
        threading.Thread(target=loop, args=job, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 9108), Handler).serve_forever()


if __name__ == "__main__":
    main()
