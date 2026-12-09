# WebRTC on a filtered network: a diagnosis case study

A video-tutoring platform kept failing for one user. Lessons hung on
**"Initializing camera…"** and never connected, while the platform's own pre-call test
passed every time. The vendor's support went through its checklist (laptop specs, cache,
browser), confirmed from its video provider's records that "the connection isn't reaching
their servers", and closed the case with "contact your ISP".

This repo documents how I traced the failure to **selective filtering of one WebRTC
provider's network**, and the split-tunnel fix that got the user teaching again. It also
includes the two analysis tools I wrote with the help of AI along the way.

> Names, accounts, IPs, hostnames and session identifiers are removed or replaced with
> documentation values (`proxy.example.com`, `203.0.113.10`).

---

## TL;DR

| | |
|---|---|
| **Symptom** | Classroom stuck on "Initializing camera…". Camera, permissions and the pre-call test all worked |
| **Key insight** | The pre-call test runs on **Vonage**; lessons run on **Agora**. Only Agora was broken |
| **Root cause** | Path filtering of Agora's edge network: TCP signaling connections timed out (`A_ROUND_WS_FAILED`), and later UDP media was dropped (1 of 32 STUN checks answered on an active pair, `P2P_FAILED` ×12) |
| **Fix, phase 1** | HTTPS forward proxy (Caddy + NaiveProxy, probe-resistant) for Agora **signaling** only, selected by a PAC rule |
| **Fix, phase 2** | sing-box TUN on the client + Hysteria2 server, tunneling Agora **TCP and UDP media** by domain and port policy. Everything else stays direct |
| **Result** | Join went from never completing or taking minutes, to ~48 s, then <10 s (phase 1). After phase 2 the user reports lessons connect normally |

---

## How the failure was found

The full write-up with timelines and evidence is in **[docs/diagnosis.md](docs/diagnosis.md)**. In short:

1. **Camera ruled out.** `getUserMedia` succeeded in <1 s in every dump. The stuck page
   never *requested* the camera; its label was just a status message.
2. **The page never reached the media stage.** webrtc-internals showed **no
   PeerConnection at all** on failed attempts.
3. **Two providers, not one.** HARs from both ends of the same lesson showed the pre-call
   test on Vonage/TokBox and the classroom on Agora. The test passing proved nothing about
   lessons.
4. **Signaling timeouts.** The tutor's Agora SDK cycled through 9 edge servers on ports
   47xx and 443 for ~2 minutes (`5s timeout close un-opens`, `A_ROUND_WS_FAILED`). The
   join succeeded 21 s *after* the student had left.
5. **Network-layer drops, intermittent.** `curl` to a failing edge stalled at the TCP SYN.
   An IP in the same /24 sometimes worked. Agora telemetry hosts got active RSTs. That
   pattern points to probabilistic filtering, not a static blocklist or a broken route.
6. **After phase 1, UDP was the next wall.** Signaling now went through the proxy, but
   media edges accepted signaling and then lost the media path. On an active pair, 1 of
   32 STUN checks got an answer, and DTLS never left `connecting`.

## Architecture

```mermaid
flowchart LR
  subgraph Laptop["User's laptop (Windows)"]
    C[Chrome] --> T[sing-box TUN]
  end
  T -- "*.agora.io, *.sd-rtn.com (TCP)\nUDP 3478, 4700-5000" --> H[Hysteria2 / QUIC] --> V[VPS] --> A[Agora edges]
  T -- "everything else\n(incl. the platform's own site)" --> I[Internet, direct]
```

- **Policy routing, not a full VPN.** Only the affected provider's traffic is tunneled.
  The platform's own website and API still see the user's real IP.
- **Probe-resistant endpoints.** Without valid credentials, both the HTTPS proxy and the
  Hysteria2 server serve an ordinary static site.
- **Phase 1 is kept as a fallback.** The Caddy/NaiveProxy proxy still runs; it carried
  signaling alone before phase 2.

## Tools

Both are dependency-free Python 3.8+.

### `tools/webrtc_dump_analyzer.py`

Summarizes `chrome://webrtc-internals` dumps: ICE/DTLS state history, every candidate pair
with its STUN request/response ratio, the selected pair, media quality (fps, freezes, loss,
jitter, quality limitation) and a verdict pointing at the failing layer.

```
$ python3 tools/webrtc_dump_analyzer.py --redact dump.txt
  --- PeerConnection 10-40
      transport T01: ICE ['connected']  DTLS ['connecting']
      candidate pairs (by bytes received):
        local                        remote                          STUN          rx          tx    rtt
        prflx/udp x.x.x.62           x.x.x.220:4702                  1/32         942        3852   98ms
      verdict:
        - DTLS never connected (states: connecting): no media path was ever established.
        - Heavy UDP loss to x.x.x.220:4702: 4/36 STUN checks answered (11%). Consistent with UDP filtering on the path.
        - TURN servers were configured but no relay candidate was gathered: no fallback path.
```

Options: `--redact` (mask public IPs), `--json`, `-v` (include signaling/gathering events).

### `tools/agora_console_summary.py`

Turns a saved browser console from an Agora Web SDK page into a connectivity timeline:
edge WebSocket opens/closes with reasons, client state changes, `p2p lost`, DTLS, and
remote publish/unpublish. It counts the two failure signatures that separate a signaling
problem from a media problem.

```
$ python3 tools/agora_console_summary.py --redact console.log
Diagnosis hints:
  - 12 edges accepted signaling but the media path failed (P2P_FAILED): UDP to those edges is being dropped.
  - 7 distinct edges opened, 6 of them later failed.
```

## Repo layout

```
docs/
  diagnosis.md          investigation, evidence, timelines
  deployment.md         server + client setup, phase 1 and phase 2
tools/
  webrtc_dump_analyzer.py
  agora_console_summary.py
server/
  caddy/                Caddyfile, systemd unit, build script, env example, decoy page
  sing-box/             Hysteria2 server config, test client config
client/
  windows/              sing-box TUN config, tunnel-helper.ps1/.bat (status + on/off)
  phase1-naive/         NaiveProxy client config and PAC file (phase 1)
```

## Results, honestly stated

- **Before:** joins failed outright, or succeeded only after minutes of retries. Students
  left or refreshed before the tutor's media arrived.
- **Phase 1** (signaling through the proxy): the first session joined after ~48 s; the SDK
  now rotated through edges quickly instead of stalling on WebSocket timeouts. The second
  session connected in under 10 s. UDP media still went direct, which left a weak spot that
  later caused an ~8-minute join (12× `P2P_FAILED`).
- **Phase 2** (media through Hysteria2): since deployment the user reports that lessons
  connect normally. No webrtc-internals dumps were captured after phase 2, so I have no
  measured join times for it.

## Notes

- Check the terms of the service you are connecting to before routing its traffic through
  a proxy. Here the vendor confirmed in writing that the block was on the network path and
  outside its control.
- Replace every placeholder (`proxy.example.com`, `203.0.113.10`, `CF_API_TOKEN`,
  `HY2_PASSWORD`, `PASSWORD`).

