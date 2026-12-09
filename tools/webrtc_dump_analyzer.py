#!/usr/bin/env python3
"""
webrtc_dump_analyzer.py - summarize chrome://webrtc-internals dumps.

Reads one or more "Create a WebRTC-Internals dump" files and prints, per peer
connection: lifetime, ICE servers, ICE/DTLS state history, every candidate pair
with its STUN request/response ratio, the selected pair, media quality, and a
short verdict that points at the most likely failure layer.

Usage:
    webrtc_dump_analyzer.py dump.txt [dump2.txt ...] [--redact] [--json] [-v]

    --redact   mask IP addresses (keeps the last octet / last group)
    --json     machine-readable output instead of the text report
    -v         also list signaling and ICE-gathering events

No third-party dependencies. Python 3.8+.
"""
import argparse
import datetime as dt
import ipaddress
import json
import re
import statistics
import sys
from urllib.parse import urlparse

# --------------------------------------------------------------------------- helpers

IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b")


def redact_ip(text, enabled):
    if not enabled or text is None:
        return text

    def mask(m):
        s = m.group(0)
        try:
            ip = ipaddress.ip_address(s)
        except ValueError:
            return s
        if ip.is_private or ip.is_loopback:
            return s
        if ip.version == 4:
            return "x.x.x." + s.rsplit(".", 1)[1]
        return "x:x::" + s.rsplit(":", 1)[1]

    return IP_RE.sub(mask, str(text))


def fmt_ms(ms):
    if ms is None:
        return "?"
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%H:%M:%S")


def num_series(values):
    return [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]


def summarize_series(values):
    n = num_series(values)
    if not n:
        return None
    return {"last": n[-1], "median": statistics.median(n), "max": max(n), "min": min(n)}


# --------------------------------------------------------------------------- stats parsing

class StatsTable:
    """Chrome stores each stat as '<id>-<field>' -> {values: '[...]', startTime, endTime}."""

    def __init__(self, raw):
        self.raw = raw
        self.ids = {}
        for key in raw:
            if key.endswith("-type"):
                sid = key[: -len("-type")]
                self.ids[sid] = self.last(sid, "type")

    def series(self, sid, field):
        entry = self.raw.get(f"{sid}-{field}")
        if not entry:
            return []
        try:
            return json.loads(entry["values"])
        except (KeyError, ValueError):
            return []

    def last(self, sid, field, default=None):
        s = self.series(sid, field)
        return s[-1] if s else default

    def of_type(self, stype):
        return [sid for sid, t in self.ids.items() if t == stype]

    def window(self):
        for key, entry in self.raw.items():
            if key.endswith("-timestamp") and "startTime" in entry:
                return entry.get("startTime"), entry.get("endTime")
        return None, None


# --------------------------------------------------------------------------- analysis

def candidate(st, cid, redact):
    if not cid:
        return None
    return {
        "type": st.last(cid, "candidateType"),
        "protocol": st.last(cid, "protocol"),
        "relayProtocol": st.last(cid, "relayProtocol"),
        "address": redact_ip(st.last(cid, "address") or st.last(cid, "ip"), redact),
        "port": st.last(cid, "port"),
        "networkType": st.last(cid, "networkType"),
        "url": st.last(cid, "url"),
    }


QUIET_EVENTS = {"signaling", "icegathering"}


def analyze_pc(pc_id, pc, redact):
    st = StatsTable(pc.get("stats", {}))
    out = {"id": pc_id, "url": urlparse(pc.get("url", "")).netloc or pc.get("url", "")}

    # ICE servers (hostnames only)
    try:
        cfg = json.loads(pc.get("rtcConfiguration", "{}"))
    except ValueError:
        cfg = {}
    servers = []
    for s in cfg.get("iceServers", []):
        for u in s.get("urls", []):
            servers.append(redact_ip(u, redact))
    out["iceServers"] = servers

    # Event history
    events = []
    for u in pc.get("updateLog", []):
        t = u.get("type")
        if t in ("oniceconnectionstatechange", "onconnectionstatechange",
                 "onicegatheringstatechange", "onsignalingstatechange", "close"):
            when = fmt_ms(u["timestamp"]) if "timestamp" in u else u.get("time", "?")
            events.append({"time": when, "event": t.replace("on", "", 1).replace("statechange", ""),
                           "value": str(u.get("value", "")).strip('"')})
        elif t == "onicecandidateerror":
            try:
                v = json.loads(u.get("value", "{}"))
            except ValueError:
                v = {}
            when = fmt_ms(u["timestamp"]) if "timestamp" in u else u.get("time", "?")
            events.append({"time": when, "event": "candidate-error",
                           "value": f"{redact_ip(v.get('url'), redact)} {v.get('errorCode')} {v.get('errorText')}"})
    out["events"] = events

    start, end = st.window()
    out["window"] = {"start": start, "end": end}

    # Transport
    transports = st.of_type("transport")
    out["transport"] = [{
        "id": t,
        "iceStates": list(dict.fromkeys(st.series(t, "iceState"))),
        "dtlsStates": list(dict.fromkeys(st.series(t, "dtlsState"))),
        "selectedPairs": list(dict.fromkeys(st.series(t, "selectedCandidatePairId"))),
    } for t in transports]

    # Candidate pairs
    pairs = []
    for cp in st.of_type("candidate-pair"):
        req = st.last(cp, "requestsSent", 0) or 0
        resp = st.last(cp, "responsesReceived", 0) or 0
        rtt = summarize_series(st.series(cp, "currentRoundTripTime"))
        pairs.append({
            "id": cp,
            "states": list(dict.fromkeys(st.series(cp, "state"))),
            "nominated": st.last(cp, "nominated"),
            "bytesSent": st.last(cp, "bytesSent", 0),
            "bytesReceived": st.last(cp, "bytesReceived", 0),
            "requestsSent": req,
            "responsesReceived": resp,
            "stunResponseRatio": round(resp / req, 3) if req else None,
            "rttMedianMs": round(rtt["median"] * 1000) if rtt else None,
            "rttMaxMs": round(rtt["max"] * 1000) if rtt else None,
            "local": candidate(st, st.last(cp, "localCandidateId"), redact),
            "remote": candidate(st, st.last(cp, "remoteCandidateId"), redact),
        })
    pairs.sort(key=lambda p: -(p["bytesReceived"] or 0))
    out["pairs"] = pairs

    # Gathered candidate types
    gathered = {}
    for ctype in ("local-candidate", "remote-candidate"):
        for cid in st.of_type(ctype):
            k = f"{ctype.split('-')[0]}:{st.last(cid, 'candidateType')}/{st.last(cid, 'protocol')}"
            gathered[k] = gathered.get(k, 0) + 1
    out["candidates"] = gathered

    # Media
    media = []
    for sid in st.of_type("inbound-rtp") + st.of_type("outbound-rtp"):
        kind = st.last(sid, "kind")
        direction = "in" if st.ids[sid] == "inbound-rtp" else "out"
        m = {"id": sid, "direction": direction, "kind": kind}
        bits = summarize_series(st.series(sid, "[bytesReceived_in_bits/s]" if direction == "in"
                                          else "[bytesSent_in_bits/s]"))
        m["kbpsMedian"] = round(bits["median"] / 1000) if bits else None
        if kind == "video":
            fps = summarize_series(st.series(sid, "framesPerSecond"))
            m["fpsMedian"] = fps["median"] if fps else None
            m["height"] = st.last(sid, "frameHeight")
            if direction == "in":
                m["freezes"] = st.last(sid, "freezeCount")
                m["freezeSeconds"] = st.last(sid, "totalFreezesDuration")
            else:
                m["qualityLimitation"] = list(dict.fromkeys(st.series(sid, "qualityLimitationReason")))
        if direction == "in":
            m["packetsReceived"] = st.last(sid, "packetsReceived")
            m["packetsLost"] = st.last(sid, "packetsLost")
            j = summarize_series(st.series(sid, "jitter"))
            m["jitterMedianMs"] = round(j["median"] * 1000, 1) if j else None
            if kind == "audio":
                m["concealedSamples"] = st.last(sid, "concealedSamples")
                m["totalSamples"] = st.last(sid, "totalSamplesReceived")
        media.append(m)
    out["media"] = media

    out["verdict"] = verdict(out)
    return out


def _is_private(addr):
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_private or ip.is_link_local


def verdict(pc):
    """Heuristics that point at the failing layer. Deliberately conservative."""
    notes = []
    dtls = [s for t in pc["transport"] for s in t["dtlsStates"]]
    ice = [s for t in pc["transport"] for s in t["iceStates"]]
    pairs = pc["pairs"]
    media_bytes = sum((p["bytesReceived"] or 0) for p in pairs)
    udp_pairs = [p for p in pairs if p["local"] and p["local"]["protocol"] == "udp" and p["requestsSent"]]

    if not pairs:
        notes.append("No candidate pairs: the connection never reached ICE (signaling or app-level failure).")
        return notes
    if "connected" not in dtls and dtls:
        notes.append(f"DTLS never connected (states: {', '.join(dtls)}): no media path was ever established.")
    # Aggregate STUN checks per remote endpoint, ignoring local host candidates on
    # private addresses (VPN/VM adapters that can never reach the internet).
    per_remote = {}
    for p in udp_pairs:
        loc = p["local"] or {}
        addr = (loc.get("address") or "")
        if loc.get("type") == "host" and _is_private(addr):
            continue
        key = f"{p['remote']['address']}:{p['remote']['port']}"
        req, resp = per_remote.get(key, (0, 0))
        per_remote[key] = (req + p["requestsSent"], resp + p["responsesReceived"])
    for key, (req, resp) in per_remote.items():
        if req >= 10 and resp / req < 0.2:
            notes.append(f"Heavy UDP loss to {key}: {resp}/{req} STUN checks answered "
                         f"({resp / req:.0%}). Consistent with UDP filtering on the path.")
    if "relay" not in " ".join(pc["candidates"].keys()) and pc["iceServers"]:
        if any(s.startswith(("turn:", "turns:")) for s in pc["iceServers"]):
            notes.append("TURN servers were configured but no relay candidate was gathered: no fallback path.")
    if media_bytes > 1_000_000 and "connected" in dtls:
        notes.append("Media flowed on the selected pair.")
    if "disconnected" in ice or "failed" in ice:
        notes.append(f"ICE state history includes: {', '.join(ice)}.")
    for m in pc["media"]:
        if m["kind"] == "video" and m["direction"] == "in" and (m.get("freezes") or 0) > 0:
            notes.append(f"Inbound video froze {m['freezes']}x ({m.get('freezeSeconds') or 0:.1f}s total).")
        if m["kind"] == "video" and m["direction"] == "out" and "bandwidth" in (m.get("qualityLimitation") or []):
            notes.append("Outbound video was bandwidth-limited at times.")
    return notes or ["Nothing abnormal detected by the heuristics."]


def track_label(raw):
    try:
        info = json.loads(raw) if raw else None
    except ValueError:
        return None
    return info.get("label") if isinstance(info, dict) else None


def analyze_dump(path, redact):
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    gum = []
    for g in d.get("getUserMedia", []):
        gum.append({
            "time": fmt_ms(g.get("timestamp")),
            "origin": g.get("origin") or urlparse(g.get("url", "")).netloc,
            "video": track_label(g.get("video_track_info")),
            "audio": track_label(g.get("audio_track_info")),
            "error": g.get("error"),
        })
    return {
        "file": path,
        "dumpedAt": fmt_ms(d.get("timestamp")),
        "userAgent": d.get("UserAgent"),
        "getUserMedia": gum,
        "peerConnections": [analyze_pc(k, v, redact) for k, v in d.get("PeerConnections", {}).items()],
    }


# --------------------------------------------------------------------------- report

def print_report(r, verbose=False):
    p = print
    p(f"\n{'=' * 78}\n{r['file']}  (dumped {r['dumpedAt']} UTC)")
    if r["userAgent"]:
        p(f"  UA: {r['userAgent']}")
    if r["getUserMedia"]:
        p("  getUserMedia:")
        for g in r["getUserMedia"]:
            dev = ", ".join(x for x in (g["video"], g["audio"]) if x) or "(request)"
            p(f"    {g['time']}  {g['origin'] or ''}  {dev}{'  ERROR ' + g['error'] if g['error'] else ''}")
    if not r["peerConnections"]:
        p("  No peer connections in this dump: the page never created one "
          "(or it was closed before the dump was saved).")
        return
    for pc in r["peerConnections"]:
        w = pc["window"]
        p(f"\n  --- PeerConnection {pc['id']}  {pc['url']}")
        if w["start"]:
            p(f"      stats window: {w['start']} -> {w['end']}")
        if pc["iceServers"]:
            p(f"      ICE servers: {', '.join(pc['iceServers'])}")
        p(f"      candidates gathered: {pc['candidates']}")
        for t in pc["transport"]:
            p(f"      transport {t['id']}: ICE {t['iceStates']}  DTLS {t['dtlsStates']}")
        if pc["events"]:
            p("      state history:")
            for e in pc["events"]:
                if not verbose and e["event"] in QUIET_EVENTS:
                    continue
                p(f"        {e['time']:>12}  {e['event']:<18} {e['value']}")
        if pc["pairs"]:
            p("      candidate pairs (by bytes received):")
            p(f"        {'local':<28} {'remote':<26} {'STUN':>9} {'rx':>11} {'tx':>11} {'rtt':>6}  states")
            for cp in pc["pairs"]:
                l, rm = cp["local"] or {}, cp["remote"] or {}
                loc = f"{l.get('type')}/{l.get('protocol')} {l.get('address')}"
                rem = f"{rm.get('address')}:{rm.get('port')}"
                stun = f"{cp['responsesReceived']}/{cp['requestsSent']}"
                rtt = f"{cp['rttMedianMs']}ms" if cp["rttMedianMs"] is not None else "-"
                p(f"        {loc[:28]:<28} {rem[:26]:<26} {stun:>9} {cp['bytesReceived']:>11} "
                  f"{cp['bytesSent']:>11} {rtt:>6}  {','.join(cp['states'])}")
        if pc["media"]:
            p("      media:")
            for m in pc["media"]:
                bits = [f"{m['direction']:<3} {m['kind']:<5}", f"{m['kbpsMedian']} kbps" if m["kbpsMedian"] is not None else ""]
                if m["kind"] == "video":
                    if m.get("height"):
                        bits.append(f"{m.get('height')}p @ {m.get('fpsMedian')} fps")
                    if m["direction"] == "in":
                        bits.append(f"freezes {m.get('freezes')} ({m.get('freezeSeconds')}s)")
                    else:
                        bits.append(f"limited by {m.get('qualityLimitation')}")
                if m["direction"] == "in":
                    bits.append(f"lost {m.get('packetsLost')}/{m.get('packetsReceived')}  jitter {m.get('jitterMedianMs')}ms")
                p("        " + "  ".join(b for b in bits if b))
        p("      verdict:")
        for n in pc["verdict"]:
            p(f"        - {n}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("dumps", nargs="+", help="webrtc-internals dump file(s)")
    ap.add_argument("--redact", action="store_true", help="mask public IP addresses")
    ap.add_argument("--json", action="store_true", help="print JSON instead of a text report")
    ap.add_argument("-v", "--verbose", action="store_true", help="include signaling/gathering events")
    args = ap.parse_args(argv)

    results = []
    for path in args.dumps:
        try:
            results.append(analyze_dump(path, args.redact))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"{path}: cannot parse ({e})", file=sys.stderr)
    if args.json:
        json.dump(results, sys.stdout, indent=2, default=str)
        print()
    else:
        for r in results:
            print_report(r, args.verbose)
    return 0 if results else 1


if __name__ == "__main__":
    sys.exit(main())
