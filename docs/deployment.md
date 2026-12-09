# Deployment

Replace every placeholder: `proxy.example.com`, `203.0.113.10`, `CF_API_TOKEN`,
`HY2_PASSWORD`, `PASSWORD`, `user`.

## Prerequisites

- A VPS outside the filtered network (Ubuntu 24.04 used here).
- A domain on Cloudflare. Create an A record for `proxy.example.com` pointing at the VPS,
  set to **DNS only**: Cloudflare's proxy can't carry either tunnel.
- A Cloudflare API token with **Zone → DNS → Edit** for the zone (DNS-01 certificates, so
  ports 80 and 443 are never needed).

## Phase 1: HTTPS forward proxy for signaling (optional fallback)

Server:
```bash
sudo bash server/caddy/build.sh
sudo useradd --system --home /var/lib/caddy-naive --create-home --shell /usr/sbin/nologin caddy-naive
sudo mkdir -p /etc/caddy-naive /var/www/decoy
sudo cp server/caddy/Caddyfile /etc/caddy-naive/
sudo cp server/caddy/decoy/index.html /var/www/decoy/
sudo cp server/caddy/env.example /etc/caddy-naive/env && sudo chmod 600 /etc/caddy-naive/env   # then edit
sudo cp server/caddy/caddy-naive.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now caddy-naive
```

Verify:
```bash
curl -s https://proxy.example.com:8443/                    # decoy page
curl -sv -o /dev/null -x 'https://user:PASS@proxy.example.com:8443' https://webrtc2-ap-web-1.agora.io/
#   expect: "Padding:" header on CONNECT 200, then CN=*.agora.io and an HTTP status
```

Client (Windows): NaiveProxy release → `C:\naive\naive.exe` with
`client/phase1-naive/config.example.json`. Host `client/phase1-naive/proxy.pac` and set it
under Windows proxy settings → "Use setup script", or start Chrome with
`--proxy-pac-url=...`.

## Phase 2: sing-box TUN + Hysteria2 (signaling and media)

Server:
```bash
sudo mkdir -p /etc/apt/keyrings
sudo curl -fsSL https://sing-box.app/gpg.key -o /etc/apt/keyrings/sagernet.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/sagernet.asc] https://deb.sagernet.org/ * *" \
  | sudo tee /etc/apt/sources.list.d/sagernet.list
sudo apt update && sudo apt install -y sing-box          # 1.14+ for certificate_providers

sudo cp server/sing-box/config.json /etc/sing-box/config.json   # fill in CF_API_TOKEN, HY2_PASSWORD
sudo sing-box check -c /etc/sing-box/config.json
sudo systemctl enable --now sing-box
sudo ufw allow 8444/udp
```
UDP 8444 rather than 8443: Caddy also binds UDP 8443 for HTTP/3.

Test from any Linux machine:
```bash
sing-box run -c server/sing-box/test-client.example.json &
curl -x socks5h://127.0.0.1:2080 https://api.ipify.org      # must print the VPS IP
```

Client (Windows):
1. Put the sing-box Windows release (the same version) in `C:\singbox\`.
2. Copy `client/windows/sing-box.example.json` to `C:\singbox\config.json`, fill in the
   password, and run `sing-box.exe check -c C:\singbox\config.json`.
3. Copy `tunnel-helper.ps1` and `.bat` to `C:\singbox\`. Set `$VpsIp` and `$VpsHost` in the
   `.ps1`, and give the user a shortcut to the `.bat`. It asks for elevation, because the
   TUN adapter needs Administrator.
4. Remove the phase-1 client pieces. The helper stops `naive.exe` and clears the PAC
   setting on ON, and warns about a `--proxy-pac-url` Chrome shortcut.

The helper shows: server online, tunnel process, TUN adapter, exit IP equal to the VPS, and
Agora reachable, then a single green / yellow / red verdict for a non-technical user.

## Verifying a call

- `chrome://webrtc-internals`: the selected pair is UDP to an Agora edge (routing is
  transparent), connected on the first edge, with no `P2P_FAILED` in the console.
- VPS: `ss -unp | grep sing-box` shows UDP flows to edges on 47xx during the call.
- Save the dump and console if anything fails, then run both tools in `tools/`.
