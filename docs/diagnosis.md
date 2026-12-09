# Diagnosis

How a "camera won't initialize" ticket turned out to be selective filtering of a WebRTC
provider's edge network. Times are UTC. IPs and identifiers are masked.

## 1. Starting point

- **Symptom:** the tutor's classroom page showed "Initializing camera…" indefinitely.
  Students waited, then left or refreshed.
- **What worked:** the platform's pre-call test passed every time, with camera, microphone
  and a loopback stream.
- **Vendor support's position:** check laptop specs, clear the cache, try another browser.
  Later they wrote that the video provider's records showed the join attempts "aren't
  reaching their servers at all", and advised contacting the ISP.

## 2. Hypotheses and how each was ruled out

| Hypothesis | Evidence | Verdict |
|---|---|---|
| Broken or busy camera | `getUserMedia` returned the webcam track in 0.6–0.7 s on every attempt, and the stream ran in the pre-call test | Ruled out |
| Camera permission | After a permission reset there was no prompt at all. Chrome prompts on any `getUserMedia` call, so the page simply never asked | Ruled out (the stall came before the camera request) |
| Missing session token | Console showed `401` with `sessionToken [No Token]` on every API call | Red herring: a stale session on a page left open. Absent from all later captures |
| `ERR_CONNECTION_RESET` | The reset request was a third-party tracking pixel loaded via the tag manager | Red herring |
| Clock skew | System clock synced | Ruled out |
| Extensions or profile state | Reproduced in Incognito with extensions disabled | Ruled out |
| Home ISP or router | Reproduced on a mobile hotspot | Narrowed, not ruled out: both paths could share upstream filtering |

## 3. The key observation: two providers

HAR files and webrtc-internals dumps from **both ends of the same lesson** showed:

- **Pre-call test:** Vonage/TokBox (`api-standard.opentok.com`, media server in EU-Central). Worked.
- **Classroom:** Agora (`*.agora.io`, `*.sd-rtn.com`). Failed.

The passing test was evidence about the wrong network.

## 4. Signaling failure (first capture)

The student side joined Agora immediately. The tutor side:

| Time | Student | Tutor |
|---|---|---|
| 15:12:21 | Gateway request OK on first try | |
| 15:12:22 | Edge WebSocket opened, `join` OK | |
| 15:12:38 | | All 4 gateway requests time out (5 s) |
| 15:12:44 | | Gateway retry succeeds |
| 15:13:00–15:14:20 | waiting | ~12 rounds of edge WebSocket failures across 9 edge IPs, ports 47xx and the 443 fallback |
| 15:13:47 | | webrtc-internals: **no PeerConnection** (the SDK never got that far) |
| 15:14:05 | **Student leaves** | still failing |
| 15:14:26 | | One edge WebSocket opens; `join_v3` succeeds, **21 s after the student left** |

SDK messages on the tutor side: `5s timeout close un-opens`, `443: failed 47xx: failed`,
`chooseBestWebsocket error: A_ROUND_WS_FAILED`, close code `1006`.

## 5. Characterizing the filter

- **It drops at the network layer.** `curl -v` to a failing edge stalled at `Trying
  x.x.x.201:4707...` and never got as far as a TLS ClientHello. The SYN went unanswered.
  So this was not SNI-based DPI.
- **It's intermittent, and not a static blocklist.** The same edge passed and failed on
  different runs, and two IPs in one /24 behaved differently seconds apart.
- **It sometimes resets actively.** Agora telemetry uploads got `ERR_CONNECTION_RESET`.
- **It's provider-selective.** Zoom and Vonage worked on the same machine and network.
- **The SDK's timeouts amplify it.** Agora gives each WebSocket round 2 s, then 5 s. A
  handshake that would have completed late gets abandoned, so a slow path looks like a
  blocked one.

The working model: probabilistic dropping or throttling of traffic to Agora's edge
network, upstream of both the home connection and the mobile carrier.

## 6. Phase 1 result, and the next wall

With Agora signaling going through an HTTPS forward proxy:

- **Signaling recovered.** Every gateway and edge WebSocket went through the tunnel and
  connected immediately. There were no `A_ROUND_WS_FAILED` errors.
- **Media went direct over UDP,** as designed. The selected pair was the tutor's public IP
  to `x.x.x.2:4702`. Received video was 640×480 at 15 fps with 0 freezes.
- **But six edges in a row** accepted signaling and then hit `on_p2p_lost` after ~11 s,
  before a seventh carried media. The join took ~48 s; a later session connected in <10 s.

A later session showed how bad the UDP side could get:

| Time | Event |
|---|---|
| 08:56:47 | Tutor opens the classroom |
| 09:01:33 | Agora client joins; the student is already publishing |
| 09:01:44 | First `p2p lost` → `P2P_FAILED`, move to the next edge |
| 09:02:05 | **Student leaves and rejoins** (they couldn't see or hear the tutor) |
| 09:01:45–09:05:06 | **12 `P2P_FAILED` cycles**, every 13–20 s |
| 09:05:07 | Edge `x.x.x.222:4718` carries media; the lesson runs |

The webrtc-internals dumps from the failed attempts show why:

| Edge | STUN checks (active pair) | Answered | DTLS |
|---|---|---|---|
| `x.x.x.220:4702` | 32 | 1 | stuck in `connecting` |
| `x.x.x.42:4709` | 33 | 1 | stuck in `connecting` |

ICE flickered to "connected" on the single answered check, but DTLS could never complete.
TURN-over-TLS servers were configured, yet no relay candidate was ever gathered, so there
was no fallback path. That made the case for **phase 2**: tunnel UDP media as well.

## 7. Phase 2

sing-box in TUN mode on the client routes `*.agora.io`, `*.sd-rtn.com` and UDP 3478 /
4700–5000 over Hysteria2 (QUIC) to the VPS. Everything else stays direct. Since deployment
the user reports lessons connect normally. No post-phase-2 dumps were collected.

## Tools used

- `chrome://webrtc-internals` dumps, analysed with `tools/webrtc_dump_analyzer.py`
- Browser console logs, analysed with `tools/agora_console_summary.py`
- HAR exports from both endpoints, slimmed with `jq` (response bodies stripped for
  non-API requests; a 100 MB HAR came down to a few MB)
- `curl -v` A/B tests: direct vs `--socks5-hostname` through the tunnel; SNI vs `--resolve` IP-only
- `ss -tnp` / `ss -unp` on the VPS to watch both legs of the tunnel live
