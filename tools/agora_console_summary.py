#!/usr/bin/env python3
"""
agora_console_summary.py - pull the connection story out of an Agora Web SDK console log.

Save the browser console (right-click > "Save as...") from a page that uses the
Agora Web SDK, then run this on it. It prints a timeline of the events that matter
for connectivity and counts the failure signatures:

  * signaling: websocket open/close (with close code and reason), A_ROUND_WS_FAILED
  * client state: DISCONNECTED/CONNECTING/CONNECTED/RECONNECTING transitions
  * media path: "p2p lost", P2P_FAILED, DTLS state changes
  * remote users: published / unpublished / subscribe success

Times are the SDK's own timestamps (browser local time).

Usage:
    agora_console_summary.py console.log [--all] [--redact]
"""
import argparse
import collections
import re
import sys

TS = r"(\d{2}:\d{2}:\d{2}:\d{1,3})"
LINE = re.compile(TS + r" Agora-SDK \[(\w+)\]: (.*)")

PATTERNS = [
    ("ws-open",      re.compile(r"websocket opened: (\S+)")),
    ("ws-close",     re.compile(r"websocket close (\S+), code: (\d+), reason: (\w+)")),
    ("ws-round",     re.compile(r"chooseBestWebsocket error: (A_ROUND_WS_FAILED)")),
    ("ws-timeout",   re.compile(r"(5s timeout close un-opens.*)")),
    ("state",        re.compile(r"connection state change: (\w+) -> (\w+)")),
    ("p2p-lost",     re.compile(r"receive p2p lost")),
    ("dtls",         re.compile(r"DTLSTransportStateChange\((\w+)\)")),
    ("remote-pub",   re.compile(r"remote user (\d+) published (\w+)")),
    ("remote-unpub", re.compile(r"remote user (\d+) unpublished (\w+)")),
    ("subscribed",   re.compile(r"subscribe success user (\d+), mediaType: (\w+)")),
    ("exception",    re.compile(r"receive exception msg, code: (\d+), msg: (\w+)")),
]

HOST_IP = re.compile(r"(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})(\.edge\.)")


def redact(text, on):
    return HOST_IP.sub(r"x-x-x-\4\5", text) if on else text


def describe(kind, m):
    g = m.groups()
    return {
        "ws-open":      lambda: f"signaling WS opened   {g[0]}",
        "ws-close":     lambda: f"signaling WS closed   {g[0]}  code {g[1]}  {g[2]}",
        "ws-round":     lambda: "WS round failed       A_ROUND_WS_FAILED (no edge answered this round)",
        "ws-timeout":   lambda: f"WS timeout            {g[0][:80]}",
        "state":        lambda: f"client state          {g[0]} -> {g[1]}",
        "p2p-lost":     lambda: "media path lost       p2p lost",
        "dtls":         lambda: f"DTLS                  {g[0]}",
        "remote-pub":   lambda: f"remote user {g[0]} published {g[1]}",
        "remote-unpub": lambda: f"remote user {g[0]} unpublished {g[1]}",
        "subscribed":   lambda: f"subscribed to {g[0]} {g[1]}",
        "exception":    lambda: f"server exception      {g[0]} {g[1]}",
    }[kind]()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Summarize an Agora Web SDK console log.")
    ap.add_argument("log")
    ap.add_argument("--all", action="store_true",
                    help="show repeated subscribe/DTLS events too (default collapses them)")
    ap.add_argument("--redact", action="store_true", help="mask edge IPs embedded in hostnames")
    args = ap.parse_args(argv)

    counts = collections.Counter()
    close_reasons = collections.Counter()
    edges_opened, edges_failed = set(), set()
    timeline = []
    first = last = None

    with open(args.log, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            m = LINE.search(raw)
            if not m:
                continue
            ts, _level, msg = m.groups()
            first = first or ts
            last = ts
            for kind, pat in PATTERNS:
                pm = pat.search(msg)
                if not pm:
                    continue
                counts[kind] += 1
                if kind == "ws-open":
                    edges_opened.add(pm.group(1))
                if kind == "ws-close":
                    close_reasons[pm.group(3)] += 1
                    if pm.group(3) in ("P2P_FAILED", "A_ROUND_WS_FAILED") and pm.group(1) != "undefined":
                        edges_failed.add(pm.group(1))
                quiet = kind in ("subscribed", "dtls") and not args.all
                if not quiet or (kind == "dtls" and pm.group(1) == "connected"):
                    timeline.append((ts, redact(describe(kind, pm), args.redact)))
                break

    if first is None:
        print("No Agora-SDK lines found. Was the console saved from the classroom page?")
        return 1

    print(f"Agora SDK log  {first} -> {last}\n")
    print("Timeline:")
    prev = None
    for ts, text in timeline:
        if text == prev:
            continue
        print(f"  {ts:>13}  {text}")
        prev = text

    print("\nCounts:")
    for kind in ("ws-open", "ws-round", "ws-timeout", "p2p-lost", "state", "dtls", "remote-pub", "subscribed"):
        if counts[kind]:
            print(f"  {kind:<12} {counts[kind]}")
    if close_reasons:
        print("  WS close reasons: " + ", ".join(f"{r} x{n}" for r, n in close_reasons.most_common()))

    print("\nDiagnosis hints:")
    if counts["ws-round"]:
        print(f"  - {counts['ws-round']} signaling rounds where no edge WebSocket opened: "
              "TCP/TLS to Agora edges is failing (filtering, DNS, or firewall).")
    if close_reasons.get("P2P_FAILED"):
        print(f"  - {close_reasons['P2P_FAILED']} edges accepted signaling but the media path failed "
              "(P2P_FAILED): UDP to those edges is being dropped.")
    if counts["state"] and not counts["ws-round"] and not close_reasons.get("P2P_FAILED"):
        print("  - No signaling or media-path failure signatures found.")
    if edges_opened:
        print(f"  - {len(edges_opened)} distinct edges opened, {len(edges_failed)} of them later failed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
