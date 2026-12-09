// Phase 1: send only Agora signaling through the local NaiveProxy client.
// If naive.exe is not running, Chrome falls back to DIRECT.
function FindProxyForURL(url, host) {
  if (dnsDomainIs(host, ".agora.io") || dnsDomainIs(host, ".sd-rtn.com"))
    return "SOCKS5 127.0.0.1:1080; DIRECT";
  return "DIRECT";
}
