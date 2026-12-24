"""Run only against the throwaway local-mock server in CI."""
import json
import time

import monitor as m


def verify():
    base = "http://127.0.0.1:17300"
    code, raw = m.request(base + "/api/config")
    config = json.loads(raw)
    if code != 200 or config["mode"] != "mock" or config["network"] != "local-mock":
        raise RuntimeError("requires isolated local-mock")
    for route in ("home", "health", "history", "submit"):
        assert m.probe(route, base)["probe_success"], route
    assert m.probe("lookup", base)["probe_success"]
    # No running sender and no real keys. Seed one local record to test both endpoints.
    body = dict(asset="ckb", address="ckt1qyqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqu0ensu",
                amount=10000, request_id="local-contract-test")
    code, raw = m.request(base + "/api/claims", body)
    assert code == 200, code
    claim = json.loads(raw)
    latest = []
    assert m.probe("history", base, latest=latest)["probe_success"]
    assert latest == [claim["id"]]
    assert m.probe("lookup", base, latest=latest)["probe_success"]
    m.STATS = base + "/api/stats"
    for _ in range(25):
        m.stats()
        if 'ckb_faucet_requests{asset="ckb",state="queued"} 1' in m.cache["queue"]:
            print("Upstream HTTP contract passed")
            return
        time.sleep(1)
    raise RuntimeError("queue did not reflect local claim")


if __name__ == "__main__":
    verify()
