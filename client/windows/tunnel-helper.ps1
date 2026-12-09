<#
  Tunnel helper (sing-box TUN + Hysteria2)
  Checks the tunnel and turns it on/off. Must run as Administrator (the .bat handles that).

  Usage:  tunnel-helper.bat            -> menu
          tunnel-helper.bat status | on | off
#>
param([ValidateSet('menu','status','on','off')][string]$Action = 'menu')

# ---- settings -------------------------------------------------------------
$SbDir     = 'C:\singbox'
$SbExe     = Join-Path $SbDir 'sing-box.exe'
$SbCfg     = Join-Path $SbDir 'config.json'
$TunName   = 'agora-tun'
$VpsHost   = 'proxy.example.com'
$VpsIp     = '203.0.113.10'
$VpsTcp    = 8443                      # Caddy, used only as an "is the server up" check
$TestUrl   = 'https://webrtc2-ap-web-1.agora.io/'
$IpUrl     = 'https://api.ipify.org'   # routed through the tunnel by the client config
$RegPath   = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
# ---------------------------------------------------------------------------

function Show-Line([string]$State, [string]$Label, [string]$Detail) {
  $tag, $color = switch ($State) {
    'ok'   { '[ OK ]', 'Green' }
    'off'  { '[ -- ]', 'DarkGray' }
    'warn' { '[WARN]', 'Yellow' }
    default{ '[FAIL]', 'Red' }
  }
  Write-Host "  $tag " -ForegroundColor $color -NoNewline
  Write-Host $Label -NoNewline
  if ($Detail) { Write-Host "  $Detail" -ForegroundColor DarkGray } else { Write-Host '' }
}

function Get-SingBox { Get-Process -Name 'sing-box' -ErrorAction SilentlyContinue }
function Get-Tun     { Get-NetAdapter -Name $TunName -ErrorAction SilentlyContinue | Where-Object Status -eq 'Up' }
function Get-PacUrl  { (Get-ItemProperty -Path $RegPath -Name AutoConfigURL -ErrorAction SilentlyContinue).AutoConfigURL }

function Test-Tcp([string]$TargetHost, [int]$Port, [int]$TimeoutMs = 4000) {
  $c = New-Object System.Net.Sockets.TcpClient
  try   { return $c.ConnectAsync($TargetHost, $Port).Wait($TimeoutMs) }
  catch { return $false }
  finally { $c.Close() }
}

# Legacy phase-1 pieces that should no longer be active
function Get-LegacyProblems {
  $p = @()
  if (Get-Process -Name naive -ErrorAction SilentlyContinue) { $p += 'old NaiveProxy is running' }
  if (Get-PacUrl) { $p += 'old Windows proxy setting is still set' }
  $pacChrome = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue |
               Where-Object { $_.CommandLine -match 'proxy-pac-url' }
  if ($pacChrome) { $p += 'Chrome was started with --proxy-pac-url (fix the shortcut)' }
  return $p
}

function Show-Status {
  Write-Host ''
  Write-Host '  Tunnel status' -ForegroundColor Cyan
  Write-Host '  --------------------'

  $legacy = Get-LegacyProblems
  if ($legacy) { Show-Line warn 'Old proxy leftovers' ($legacy -join '; ') }

  if (Test-Tcp $VpsHost $VpsTcp) { Show-Line ok   'Server online' }
  else                           { Show-Line fail 'Server online' "cannot reach $VpsHost" }

  $sb  = Get-SingBox
  $tun = Get-Tun
  if (-not $sb)  { Show-Line off  'Tunnel program' 'stopped' }
  else           { Show-Line ok   'Tunnel program' "running (pid $($sb[0].Id))" }

  if (-not $sb)  { Show-Line off  'Tunnel adapter' 'off' }
  elseif ($tun)  { Show-Line ok   'Tunnel adapter' $TunName }
  else           { Show-Line fail 'Tunnel adapter' "$TunName is missing - see $SbDir\sing-box.log" }

  $exitOk = $false; $agoraOk = $false
  if ($sb -and $tun) {
    $ip = (& curl.exe -s --max-time 12 $IpUrl 2>$null)
    $exitOk = ($ip -eq $VpsIp)
    if ($exitOk)  { Show-Line ok   'Traffic goes through server' }
    elseif ($ip)  { Show-Line fail 'Traffic goes through server' "exit IP is $ip, expected $VpsIp" }
    else          { Show-Line fail 'Traffic goes through server' 'no answer - server may be blocked (UDP 8444)' }

    $code = (& curl.exe -s -o NUL -w '%{http_code}' --max-time 12 $TestUrl 2>$null)
    $agoraOk = ($code -match '^[1-5]\d\d$')
    if ($agoraOk) { Show-Line ok   'Agora reachable' }
    else          { Show-Line fail 'Agora reachable' "no answer (code $code)" }
  } else {
    Show-Line off 'Traffic goes through server' 'skipped'
    Show-Line off 'Agora reachable' 'skipped'
  }

  Write-Host ''
  if ($sb -and $tun -and $exitOk -and $agoraOk -and -not $legacy) {
    Write-Host '  >>> TUNNEL IS WORKING. You can start your call. <<<' -ForegroundColor Black -BackgroundColor Green
  } elseif (-not $sb) {
    Write-Host '  >>> Tunnel is OFF. Turn it ON before a call. <<<' -ForegroundColor Black -BackgroundColor Yellow
  } else {
    Write-Host '  >>> TUNNEL HAS A PROBLEM. Send a screenshot of this window to your admin. <<<' -ForegroundColor White -BackgroundColor Red
  }
}

function Start-Tunnel {
  if (-not (Test-Path $SbExe) -or -not (Test-Path $SbCfg)) {
    Write-Host "  Missing $SbExe or $SbCfg" -ForegroundColor Red; return
  }
  # Clean up phase-1 leftovers so nothing fights the tunnel
  Get-Process -Name naive -ErrorAction SilentlyContinue | Stop-Process -Force
  if (Get-PacUrl) {
    Remove-ItemProperty -Path $RegPath -Name AutoConfigURL -ErrorAction SilentlyContinue
    Write-Host '  Removed the old Windows proxy setting.' -ForegroundColor Yellow
  }
  if (Get-SingBox) { Write-Host '  Tunnel is already running.'; return }

  # Run through cmd so startup errors (bad config, no admin rights) land in startup.log;
  # sing-box only writes its own log file once the config has loaded.
  $startLog = Join-Path $SbDir 'startup.log'
  Remove-Item $startLog -ErrorAction SilentlyContinue
  $cmdLine  = "/d /s /c `"`"$SbExe`" run -c `"$SbCfg`" -D `"$SbDir`" > `"$startLog`" 2>&1`""
  Start-Process -FilePath "$env:ComSpec" -ArgumentList $cmdLine -WorkingDirectory $SbDir -WindowStyle Hidden

  Write-Host '  Starting tunnel' -NoNewline
  for ($i = 0; $i -lt 80; $i++) {                       # up to 20 s
    if (Get-Tun) { Write-Host ' done.' -ForegroundColor Green; Start-Sleep 1; return }
    if ($i -gt 8 -and -not (Get-SingBox)) {
      Write-Host ' sing-box exited.' -ForegroundColor Red
      if (Test-Path $startLog) {
        Write-Host '  ---- startup.log ----' -ForegroundColor DarkGray
        Get-Content $startLog -Tail 15 | ForEach-Object { Write-Host "  $_" }
      }
      return
    }
    Start-Sleep -Milliseconds 250; Write-Host '.' -NoNewline
  }
  if (Get-SingBox) {
    Write-Host " sing-box is running but adapter '$TunName' did not come up." -ForegroundColor Red
    Write-Host "  Adapters seen:" -ForegroundColor DarkGray
    Get-NetAdapter -IncludeHidden -ErrorAction SilentlyContinue |
      Where-Object { $_.InterfaceDescription -match 'tun|wintun' -or $_.Name -match 'tun' } |
      ForEach-Object { Write-Host "    $($_.Name)  [$($_.Status)]  $($_.InterfaceDescription)" }
  }
}

function Stop-Tunnel {
  $p = Get-SingBox
  if (-not $p) { Write-Host '  Tunnel is already stopped.'; return }
  $p | Stop-Process -Force
  Write-Host '  Tunnel stopped.' -ForegroundColor Yellow
}

switch ($Action) {
  'status' { Show-Status }
  'on'     { Start-Tunnel; Show-Status }
  'off'    { Stop-Tunnel;  Show-Status }
  'menu'   {
    while ($true) {
      Clear-Host
      Show-Status
      Write-Host ''
      Write-Host '  [1] Turn ON    [2] Turn OFF    [3] Check again    [Q] Quit'
      switch ((Read-Host '  Choose').Trim().ToLower()) {
        '1' { Start-Tunnel; Start-Sleep 1 }
        '2' { Stop-Tunnel;  Start-Sleep 1 }
        '3' { }
        default { return }
      }
    }
  }
}
