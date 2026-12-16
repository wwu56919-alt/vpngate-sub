#!/usr/bin/env python3
"""Delay-test every proxy in a Mihomo config via a local mihomo instance and
rewrite the config keeping only nodes that actually pass traffic.

Usage: filter_alive.py <config.yaml> <mihomo-binary>
Exits non-zero (leaving the file untouched) if too few nodes survive, so a
bad test environment never publishes an empty subscription.
"""
import concurrent.futures
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import yaml

CONFIG, MIHOMO = sys.argv[1], sys.argv[2]
MIN_ALIVE = {"JP": 6, "KR": 4}

cfg = yaml.safe_load(open(CONFIG))
names = [p["name"] for p in cfg.get("proxies", [])]
print(f"testing {len(names)} nodes", flush=True)

test_cfg = dict(cfg)
test_cfg["external-controller"] = "127.0.0.1:9090"
with open("/tmp/mihomo-test.yaml", "w") as f:
    yaml.safe_dump(test_cfg, f, allow_unicode=True)

proc = subprocess.Popen([MIHOMO, "-d", "/tmp", "-f", "/tmp/mihomo-test.yaml"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(30):
        try:
            urllib.request.urlopen("http://127.0.0.1:9090/version", timeout=2)
            break
        except Exception:
            time.sleep(0.5)

    def test(name):
        url = ("http://127.0.0.1:9090/proxies/" + urllib.parse.quote(name) +
               "/delay?timeout=20000&url=" +
               urllib.parse.quote("https://1.1.1.1/cdn-cgi/trace"))
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                return name, json.load(r).get("delay")
        except Exception:
            return name, None

    # Two rounds: OpenVPN handshake is slow; a node that fails round 1 may
    # pass once warmed up. Keep anything that passes either round.
    alive = {}
    for rnd in (1, 2, 3):
        todo = [n for n in names if n not in alive]
        with concurrent.futures.ThreadPoolExecutor(8) as ex:
            for name, delay in ex.map(test, todo):
                if isinstance(delay, int):
                    alive[name] = delay
        print(f"round {rnd}: alive {len(alive)}/{len(names)}", flush=True)
finally:
    proc.terminate()

for cc, floor in MIN_ALIVE.items():
    got = sum(1 for n in alive if n.startswith(cc + "-"))
    print(f"{cc}: {got} alive (floor {floor})")
    if got < floor:
        print("too few alive; keeping previous subscription untouched")
        sys.exit(1)

cfg["proxies"] = [p for p in cfg["proxies"] if p["name"] in alive]
for group in cfg.get("proxy-groups", []):
    if "proxies" in group:
        group["proxies"] = [n for n in group["proxies"]
                            if n in alive or not re.match(r"[A-Z]{2}-", n)]
# Thin pools (US/GB/CA/AU) can lose every node in a round. Mihomo rejects a
# config containing a group with empty `proxies` ("`use` or `proxies`
# missing"), which would break the whole subscription on the client, so drop
# emptied groups and every reference to them (repeat: dropping one group can
# empty a parent group that only referenced it).
changed = True
while changed:
    changed = False
    empty = {g["name"] for g in cfg.get("proxy-groups", [])
             if not g.get("proxies") and not g.get("use")}
    if empty:
        cfg["proxy-groups"] = [g for g in cfg["proxy-groups"]
                               if g["name"] not in empty]
        print("dropped empty groups:", ", ".join(sorted(empty)))
        changed = True
        for group in cfg["proxy-groups"]:
            if "proxies" in group:
                kept = [n for n in group["proxies"] if n not in empty]
                if kept != group["proxies"]:
                    group["proxies"] = kept
with open(CONFIG, "w") as f:
    yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
print("kept:", ", ".join(f"{n}({alive[n]}ms)" for n in alive))
