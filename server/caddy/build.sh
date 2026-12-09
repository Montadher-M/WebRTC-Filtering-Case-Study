#!/usr/bin/env bash
# Build Caddy with the naive forward proxy and Cloudflare DNS plugins.
set -euo pipefail
GO_VERSION="${GO_VERSION:-1.24.4}"
cd /tmp
curl -LO "https://go.dev/dl/go${GO_VERSION}.linux-amd64.tar.gz"
rm -rf /usr/local/go && tar -C /usr/local -xzf "go${GO_VERSION}.linux-amd64.tar.gz"
export PATH="$PATH:/usr/local/go/bin:$HOME/go/bin"
go install github.com/caddyserver/xcaddy/cmd/xcaddy@latest
xcaddy build \
  --with github.com/caddyserver/forwardproxy=github.com/klzgrad/forwardproxy@naive \
  --with github.com/caddy-dns/cloudflare
install -m 755 caddy /usr/local/bin/caddy-naive
caddy-naive list-modules | grep -E 'forward_proxy|dns.providers.cloudflare'
