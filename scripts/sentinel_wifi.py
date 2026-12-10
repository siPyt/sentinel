#!/usr/bin/env python3
"""Sentinel Wi-Fi: join a Wi-Fi network, sign the Pi in to a guest portal, log how long it stays online.

Ported from the PAMS gateway (pams-wifi helper, /api/wifi and _wifi_monitor_loop) for the Sentinel Pi.

What it is
- A small page on the Pi's own screen, http://127.0.0.1:8082/ (loopback only): scan, join, disconnect,
  forget, "Sign in to the guest portal...", and Time online.
- A check of wlan0 + internet/portal state every 30 s. Only *changes* are written, one JSON line each,
  to /var/lib/sentinel-wifi/wifi_log.jsonl, so SD-card writes stay negligible.

What it is not
- Not part of door monitoring. It runs as its own service (sentinel-wifi.service, user sentinel-wifi),
  never imports sentinel, never talks to the PLC and never touches the day files, ledger or config.yaml.
- It never changes eth0/eth1. Joining and leaving go through the root helper /usr/local/sbin/sentinel-wifi
  (one narrow sudo rule), which refuses a network that uses the same IP range as a wired link.

Standard library only: runs on the system python3, not the sentinel venv.

Usage
  sentinel_wifi.py serve [--port 8082]
  sentinel_wifi.py status              # one-shot summary, e.g. over SSH
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HELPER = os.environ.get("SENTINEL_WIFI_HELPER", "/usr/local/sbin/sentinel-wifi")
IFACE = os.environ.get("SENTINEL_WIFI_IFACE", "wlan0")
LOG_PATH = os.environ.get("SENTINEL_WIFI_LOG", "/var/lib/sentinel-wifi/wifi_log.jsonl")
SAMPLE_S = float(os.environ.get("SENTINEL_WIFI_SAMPLE_S", "30"))
DEFAULT_PORT = int(os.environ.get("SENTINEL_WIFI_PORT", "8082"))
PROFILE_PREFIX = "sentinel-wifi-"
PROBE_URL = "http://connectivitycheck.gstatic.com/generate_204"
PORTAL_FALLBACK_URL = "http://neverssl.com/"
MAX_BODY = 4096

STATE_ONLINE = "online"
STATE_PORTAL = "portal"  # joined, but a guest sign-in page is in the way
STATE_NO_INTERNET = "no_internet"
STATE_DISCONNECTED = "disconnected"


# --- small helpers -------------------------------------------------------------------------------

def run(cmd: list[str], timeout: float = 6, input_text: str | None = None) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, input=input_text, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", "not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except Exception as exc:  # noqa: BLE001 - a status page must never crash on a helper
        return 1, "", str(exc)


def nm_split(line: str) -> list[str]:
    """Split one `nmcli -t` line on unescaped ':' (nmcli escapes ':' and '\\' inside fields)."""
    out, cur, i = [], "", 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
            continue
        if c == ":":
            out.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    out.append(cur)
    return out


def _read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _ipv4(dev: str) -> str:
    """First IPv4 address/prefix of a device, e.g. '10.170.16.135/22' ('' if none)."""
    _, so, _ = run(["ip", "-4", "-o", "addr", "show", "dev", dev], timeout=4)
    for line in so.splitlines():
        parts = line.split()
        if len(parts) > 3 and parts[2] == "inet":
            return parts[3]
    return ""


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    s = max(0, int(round(seconds)))
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if d:
        return f"{d} d {h} h"
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min"
    return f"{s} s"


# --- current state -------------------------------------------------------------------------------

def wifi_conn() -> dict:
    """wlan0 as NetworkManager sees it (no root needed)."""
    cur = {
        "iface": IFACE,
        "present": os.path.exists(f"/sys/class/net/{IFACE}"),
        "connected": False,
        "profile": "",
        "ssid": "",
        "managed": False,
        "ip": "",
        "signal": None,
        "mac": _read(f"/sys/class/net/{IFACE}/address"),
    }
    rc, so, _ = run(["nmcli", "-t", "-f", "GENERAL.STATE,GENERAL.CONNECTION", "dev", "show", IFACE], timeout=5)
    if rc == 0:
        for line in so.splitlines():
            key, _, value = line.partition(":")
            value = ":".join(nm_split(value)).strip()
            if key == "GENERAL.STATE":
                cur["connected"] = value.startswith("100")
            elif key == "GENERAL.CONNECTION" and value != "--":
                cur["profile"] = value
    else:  # nmcli unavailable: fall back to the kernel's view
        cur["connected"] = _read(f"/sys/class/net/{IFACE}/operstate") == "up"
    cidr = _ipv4(IFACE)
    cur["ip"] = cidr.split("/")[0]
    if rc != 0 and not cidr:
        cur["connected"] = False
    profile = cur["profile"]
    if profile.startswith(PROFILE_PREFIX):
        cur["ssid"] = profile[len(PROFILE_PREFIX):]
        cur["managed"] = True
    return cur


def parse_networks(text: str) -> list[dict]:
    """`IN-USE:SSID:SIGNAL:SECURITY` lines -> one entry per SSID (strongest signal), in-use first."""
    seen: dict[str, dict] = {}
    for line in text.splitlines():
        f = nm_split(line)
        if len(f) < 4 or not f[1]:
            continue
        n = {
            "ssid": f[1],
            "signal": int(f[2]) if f[2].isdigit() else 0,
            "security": f[3].strip(),
            "in_use": f[0].strip() == "*",
        }
        n["open"] = n["security"] in ("", "--")
        n["enterprise"] = "802.1X" in n["security"]
        prev = seen.get(n["ssid"])
        if prev is None or n["signal"] > prev["signal"] or n["in_use"]:
            n["in_use"] = n["in_use"] or bool(prev and prev["in_use"])
            seen[n["ssid"]] = n
    return sorted(seen.values(), key=lambda n: (not n["in_use"], -n["signal"], n["ssid"].lower()))


def list_networks(scan: bool = False) -> list[dict]:
    if scan and os.path.exists(HELPER):
        rc, so, _ = run(["sudo", "-n", HELPER, "scan"], timeout=25)
    else:
        rc, so, _ = run(
            ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "ifname", IFACE,
             "--rescan", "no"],
            timeout=6,
        )
        if rc != 0 and os.path.exists(HELPER):
            rc, so, _ = run(["sudo", "-n", HELPER, "list"], timeout=10)
    return parse_networks(so) if rc == 0 else []


def check_internet() -> dict:
    """Internet + captive-portal probe (204 = open internet; anything else = a sign-in page is in the way)."""

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_a, **_k):
            return None

    # ProxyHandler({}): always probe directly from the Pi, never through a proxy from the environment.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    try:
        with opener.open(PROBE_URL, timeout=4) as r:
            code, loc = r.status, ""
    except urllib.error.HTTPError as e:
        code, loc = e.code, e.headers.get("Location", "") or ""
    except Exception:  # noqa: BLE001 - no route / DNS failure
        return {"online": False, "portal": False, "portal_url": ""}
    if code == 204:
        return {"online": True, "portal": False, "portal_url": ""}
    return {"online": False, "portal": True, "portal_url": loc if loc.startswith(("http://", "https://")) else ""}


def wired_links() -> list[dict]:
    """The other network links (eth0 PLC/PC link, eth1, ...), shown so it is obvious they are untouched."""
    out = []
    try:
        names = sorted(os.listdir("/sys/class/net"))
    except OSError:
        return out
    for name in names:
        if name in ("lo", IFACE) or name.startswith(("wl", "docker", "br-", "veth")):
            continue
        out.append({"iface": name, "state": _read(f"/sys/class/net/{name}/operstate") or "?", "ip": _ipv4(name)})
    return out


def sample() -> tuple[str, str]:
    """One cheap observation: disconnected | no_internet | portal | online, plus the network name."""
    cur = wifi_conn()
    if not cur["connected"]:
        return STATE_DISCONNECTED, cur["ssid"]
    ssid = cur["ssid"] or next((n["ssid"] for n in list_networks() if n["in_use"]), cur["profile"])
    inet = check_internet()
    state = STATE_ONLINE if inet["online"] else STATE_PORTAL if inet["portal"] else STATE_NO_INTERNET
    return state, ssid


# --- "how long does the guest network keep the Pi online?" log --------------------------------------

class WifiLog:
    """Append-only JSON-lines log of state *changes* (not every sample)."""

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        last = self.read(1)
        self._last = (last[-1]["state"], last[-1].get("ssid", "")) if last else None

    def read(self, limit: int = 2000) -> list[dict]:
        try:
            with open(self.path, encoding="utf-8") as f:
                lines = f.readlines()[-limit:]
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if isinstance(r, dict) and "ts" in r and "state" in r:
                out.append(r)
        return out

    def record(self, state: str, ssid: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            if (state, ssid) == self._last:
                return False
            self._last = (state, ssid)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"ts": round(now, 1), "state": state, "ssid": ssid}) + "\n")
            except OSError:
                pass
            return True

    def history(self, records: list[dict] | None = None, now: float | None = None) -> dict:
        """Turn the transition log into online sessions: how long each lasted and why it ended."""
        recs = self.read() if records is None else records
        now = time.time() if now is None else now
        sessions, start = [], None
        for r in recs:
            if r["state"] == STATE_ONLINE and start is None:
                start = r
            elif r["state"] != STATE_ONLINE and start is not None:
                sessions.append({
                    "ssid": start.get("ssid", ""), "start": start["ts"], "end": r["ts"],
                    "duration_s": round(r["ts"] - start["ts"]), "ended_by": r["state"],
                })
                start = None
        current = None
        if start is not None:
            current = {"ssid": start.get("ssid", ""), "since": start["ts"], "duration_s": round(now - start["ts"])}
        longest = max([s["duration_s"] for s in sessions] + ([current["duration_s"]] if current else []), default=0)
        last = recs[-1] if recs else None
        return {
            "current": current,
            "sessions": sessions[-8:][::-1],
            "longest_s": longest,
            "session_count": len(sessions),
            "monitoring_since": recs[0]["ts"] if recs else None,
            "last_state": None if last is None else {"state": last["state"], "ssid": last.get("ssid", ""),
                                                      "since": last["ts"]},
        }


def monitor_loop(log: WifiLog, stop: threading.Event, interval: float = SAMPLE_S) -> None:
    while not stop.is_set():
        try:
            log.record(*sample())
        except Exception:  # noqa: BLE001 - never let the logger kill the page
            pass
        stop.wait(interval)


# --- page API ------------------------------------------------------------------------------------

def get_status(log: WifiLog, scan: bool = False) -> dict:
    cur = wifi_conn()
    nets = list_networks(scan)
    for n in nets:
        if n["in_use"]:
            cur["signal"] = n["signal"]
            cur["ssid"] = cur["ssid"] or n["ssid"]
    inet = check_internet() if cur["connected"] else {"online": False, "portal": False, "portal_url": ""}
    return {
        "wifi": cur,
        "networks": nets,
        "internet": inet,
        "portal_fallback_url": PORTAL_FALLBACK_URL,
        "history": log.history(),
        "safety": {"ip_forward": _read("/proc/sys/net/ipv4/ip_forward") == "1", "wired": wired_links()},
        "can_manage": os.path.exists(HELPER),
        "sample_s": SAMPLE_S,
        "log_path": str(log.path),
        "ts": time.time(),
    }


def valid_ssid(ssid: str) -> bool:
    return bool(ssid) and len(ssid.encode("utf-8")) <= 32 and not ssid.startswith("-") and not any(
        ord(c) < 32 or ord(c) == 127 for c in ssid
    )


def post_action(body: dict) -> dict:
    """connect | disconnect | forget, through the root helper. The password is never logged or stored here."""
    action = body.get("action")
    if action not in ("connect", "disconnect", "forget"):
        return {"ok": False, "error": "action must be connect, disconnect or forget"}
    if not os.path.exists(HELPER):
        return {"ok": False, "error": "Wi-Fi helper not installed (run: sudo bash install-wifi.sh on the Pi)"}
    ssid = str(body.get("ssid") or "")
    if action in ("connect", "forget") and not valid_ssid(ssid):
        return {"ok": False, "error": "invalid network name"}
    if action == "connect":
        pw = str(body.get("password") or "")
        if len(pw) > 63 or any(ord(c) < 32 or ord(c) == 127 for c in pw):
            return {"ok": False, "error": "invalid password"}
        if pw and len(pw) < 8:
            return {"ok": False, "error": "a WPA password has at least 8 characters"}
        cmd = ["sudo", "-n", HELPER, "connect", ssid] + (["hidden"] if body.get("hidden") else [])
        rc, so, se = run(cmd, timeout=50, input_text=pw + "\n")
        if rc == 124:
            se = "timed out joining the network"
    elif action == "forget":
        rc, so, se = run(["sudo", "-n", HELPER, "forget", ssid], timeout=15)
    else:
        rc, so, se = run(["sudo", "-n", HELPER, "disconnect"], timeout=15)
    if rc != 0:
        return {"ok": False, "error": (se or so or f"helper failed (rc={rc})")[:300]}
    return {"ok": True}


# --- HTTP server ---------------------------------------------------------------------------------

class _Cache:
    def __init__(self, ttl: float) -> None:
        self.ttl, self._value, self._at, self._lock = ttl, None, 0.0, threading.Lock()

    def get(self, producer):
        with self._lock:
            if self._value is None or time.time() - self._at > self.ttl:
                self._value, self._at = producer(), time.time()
            return self._value

    def clear(self) -> None:
        with self._lock:
            self._value = None


def make_handler(log: WifiLog, port: int):
    cache = _Cache(3.0)

    class Handler(BaseHTTPRequestHandler):
        server_version = "SentinelWifi"

        def log_message(self, *_args) -> None:  # keep the journal quiet (SD wear)
            pass

        def _port(self) -> int:
            addr = getattr(self.server, "server_address", None)
            return addr[1] if addr and len(addr) >= 2 and addr[1] else port

        def _allowed_hosts(self) -> set[str]:
            p = self._port()
            return {f"127.0.0.1:{p}", f"localhost:{p}"}

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
                "frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _host_ok(self) -> bool:
            # Blocks DNS-rebinding: only answer when addressed as 127.0.0.1/localhost on our port.
            return self.headers.get("Host", "") in self._allowed_hosts()

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            path, _, query = self.path.partition("?")
            if path == "/":
                return self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            if path == "/api/wifi":
                try:
                    if "scan=1" in query.split("&"):
                        status = get_status(log, scan=True)
                        cache.clear()
                    else:
                        status = cache.get(lambda: get_status(log))
                    return self._json(200, status)
                except Exception as exc:  # noqa: BLE001
                    return self._json(500, {"error": str(exc)[:200]})
            return self._send(404, b"not found", "text/plain")

        def do_POST(self) -> None:  # noqa: N802
            # Only same-page JSON requests: a JSON content type forces a CORS preflight that this server
            # never answers, so another web page open in the Pi's browser cannot join/leave networks.
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            origin = self.headers.get("Origin")
            origins = {f"http://{h}" for h in self._allowed_hosts()}
            if origin and origin not in origins:
                return self._send(403, b"forbidden", "text/plain")
            if self.path != "/api/wifi":
                return self._send(404, b"not found", "text/plain")
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                return self._json(415, {"ok": False, "error": "JSON only"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length <= 0 or length > MAX_BODY:
                return self._json(413, {"ok": False, "error": "bad request size"})
            try:
                body = json.loads(self.rfile.read(length))
            except ValueError:
                return self._json(400, {"ok": False, "error": "bad JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"ok": False, "error": "bad JSON"})
            try:
                result = post_action(body)
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "error": str(exc)[:200]}
            cache.clear()
            if result.get("ok"):
                log.record(*sample())  # log the change now rather than at the next 30 s tick
                result["status"] = get_status(log)
            return self._json(200, result)

    return Handler


def serve(port: int) -> None:
    log = WifiLog(LOG_PATH)
    stop = threading.Event()
    threading.Thread(target=monitor_loop, args=(log, stop), name="wifi-monitor", daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(log, port))
    server.daemon_threads = True
    print(f"Sentinel Wi-Fi page on http://127.0.0.1:{port}/ (log: {log.path}, every {SAMPLE_S:g} s)", flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()


def print_status(port: int) -> int:
    """Summary for SSH. Prefers the running service (its internet probe is not behind the desktop gate)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/wifi", timeout=15) as r:
            st = json.loads(r.read())
        source = "service"
    except Exception:  # noqa: BLE001
        log = WifiLog(LOG_PATH)
        st = {"wifi": wifi_conn(), "internet": None, "history": log.history(), "safety": None}
        source = "log only (sentinel-wifi service not answering)"
    w, inet, h = st["wifi"], st.get("internet"), st["history"]
    fmt = lambda ts: datetime.fromtimestamp(ts).strftime("%d-%b-%Y %H:%M") if ts else "-"  # noqa: E731
    name = w.get("ssid") or w.get("profile") or "?"
    print(f"source      : {source}")
    print(f"{IFACE:<12}: " + (f"connected to {name} ({w.get('ip') or 'no IP'})" if w.get("connected") else "not connected")
          + (f", MAC {w['mac']}" if w.get("mac") else ""))
    if inet is not None:
        print("internet    : " + ("online" if inet["online"] else
                                  f"guest sign-in needed ({inet.get('portal_url') or 'portal'})" if inet["portal"] else
                                  "no internet"))
    elif h.get("last_state"):
        ls = h["last_state"]
        print(f"last logged : {ls['state']} on {ls['ssid'] or '?'} since {fmt(ls['since'])}")
    cur = h.get("current")
    print("time online : " + (f"current {format_duration(cur['duration_s'])} (since {fmt(cur['since'])})" if cur else "not online now")
          + f"; longest {format_duration(h.get('longest_s'))}; {h.get('session_count', 0)} ended sessions"
          + f"; monitoring since {fmt(h.get('monitoring_since'))}")
    for s in h.get("sessions", [])[:5]:
        print(f"   {fmt(s['start'])}  {format_duration(s['duration_s']):>12}  {s['ssid'] or '?'}  ended by: {s['ended_by']}")
    safety = st.get("safety")
    if safety:
        print("ip forward  : " + ("ON - Wi-Fi could reach the PLC network!" if safety["ip_forward"] else "off (good)"))
        for link in safety["wired"]:
            print(f"wired link  : {link['iface']} {link['state']} {link['ip'] or ''}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Sentinel Wi-Fi page and time-online log")
    p.add_argument("command", choices=("serve", "status"))
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = p.parse_args(argv)
    if args.command == "serve":
        serve(args.port)
        return 0
    return print_status(args.port)


# --- the page (no external resources; works with no internet) --------------------------------------

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Sentinel Wi-Fi</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#0f1720;--card:#17212c;--line:#263445;--text:#e6edf3;--dim:#8b9bb0;--ok:#2ea043;--warn:#d29922;--bad:#f85149;--acc:#388bfd}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.45 system-ui,sans-serif}
header{padding:14px 20px;border-bottom:1px solid var(--line);display:flex;gap:14px;align-items:baseline;flex-wrap:wrap}
header h1{margin:0;font-size:20px}header span{color:var(--dim);font-size:13px}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:16px;padding:16px 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.card h2{margin:0 0 10px;font-size:15px;color:var(--dim);text-transform:uppercase;letter-spacing:.05em}
.row{display:flex;justify-content:space-between;gap:10px;padding:5px 0;border-bottom:1px solid var(--line)}
.row:last-child{border-bottom:0}.k{color:var(--dim)}.v{text-align:right;word-break:break-all}
.pill{display:inline-block;padding:2px 10px;border-radius:99px;font-weight:600;font-size:13px}
.p-ok{background:#1b3a24;color:#56d364}.p-warn{background:#3d2e0a;color:#e3b341}.p-bad{background:#40191a;color:#ff7b72}.p-dim{background:#222d39;color:var(--dim)}
button,.btn{background:#21262d;color:var(--text);border:1px solid #3a4655;border-radius:6px;padding:7px 12px;font:inherit;cursor:pointer;text-decoration:none;display:inline-block}
button:hover,.btn:hover{border-color:var(--acc)}button.primary,.btn.primary{background:#1f6feb;border-color:#1f6feb}
button:disabled{opacity:.5;cursor:default}
.net{display:flex;align-items:center;gap:10px;padding:8px;border-radius:6px;cursor:pointer;border:1px solid transparent}
.net:hover{background:#1d2935}.net.sel{border-color:var(--acc)}.net .name{flex:1;word-break:break-all}
.bars{font-family:monospace;color:var(--dim)}.small{font-size:13px;color:var(--dim)}
input{width:100%;padding:8px;border-radius:6px;border:1px solid #3a4655;background:#0d1117;color:var(--text);font:inherit;margin:6px 0}
#msg{min-height:22px;margin-top:8px}.ok{color:#56d364}.bad{color:#ff7b72}
.portal{border:1px solid var(--warn);background:#2a2210;border-radius:8px;padding:10px 12px;margin:10px 0}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:5px 4px;border-bottom:1px solid var(--line);text-align:left}th{color:var(--dim);font-weight:500}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
</style></head><body>
<header><h1>Sentinel Wi-Fi</h1><span>Internet access only. The PLC / PC link (eth0) and door monitoring are not changed by this page.</span></header>
<main>
<section class="card"><h2>Status</h2>
  <div id="status"></div>
  <div id="portal" class="portal" hidden>
    <b>Guest sign-in needed.</b> This network shows a sign-in page before it gives internet.
    <div class="small" style="margin:6px 0">Opens in this Pi's browser, so it is the Pi that gets signed in. The browser may ask for the
    Pi's internet-gate username and password first. Accept / log in, close that window, then press <b>Check again</b>.</div>
    <div class="actions"><a id="portalLink" class="btn primary" target="_blank" rel="noopener noreferrer" href="#">Sign in to the guest portal&hellip;</a>
    <button id="recheck">Check again</button></div>
  </div>
  <div class="actions"><button id="disconnect">Disconnect</button><button id="forget" hidden>Forget this network</button></div>
  <div id="manageWarn" class="bad small" hidden>The Wi-Fi helper is not installed, so networks cannot be joined from here
  (run <code>sudo bash install-wifi.sh</code> on the Pi).</div>
</section>
<section class="card"><h2>Networks</h2>
  <div class="actions" style="margin:0 0 8px"><button id="scan">Scan</button><span id="scanNote" class="small"></span></div>
  <div id="nets"></div>
  <div id="join" hidden style="margin-top:10px;border-top:1px solid var(--line);padding-top:10px">
    <div>Join <b id="joinName"></b></div>
    <div id="entWarn" class="bad small" hidden>Enterprise (802.1X) networks such as staff Wi-Fi are not supported here.</div>
    <input id="pw" type="password" autocomplete="off" placeholder="Password (leave blank for an open network)">
    <div class="actions"><button id="joinBtn" class="primary">Join</button><button id="cancel">Cancel</button></div>
  </div>
  <details style="margin-top:12px"><summary class="small">Hidden network&hellip;</summary>
    <input id="hSsid" autocomplete="off" maxlength="32" placeholder="Network name (SSID)">
    <input id="hPw" type="password" autocomplete="off" placeholder="Password (blank if open)">
    <button id="hJoin">Join hidden network</button>
  </details>
  <div id="msg"></div>
</section>
<section class="card"><h2>Time online</h2>
  <div id="hist"></div>
  <p class="small">Checked every <span id="every">30</span> s; only changes are logged (<span id="logPath"></span>).
  Nothing signs the Pi back in to a guest page automatically: if it drops to "sign-in needed", sign in again.
  How long a session lasts is how long the guest sign-in lasts.</p>
</section>
</main>
<script>
"use strict";
const $ = id => document.getElementById(id);
let selected = null, busy = false, last = null;
function el(tag, cls, text){ const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
function dur(s){ if (s == null) return "-"; s = Math.max(0, Math.round(s)); const d = Math.floor(s/86400), h = Math.floor(s%86400/3600), m = Math.floor(s%3600/60);
  return d ? d+" d "+h+" h" : h ? h+" h "+m+" min" : m ? m+" min" : s+" s"; }
function when(ts){ return ts ? new Date(ts*1000).toLocaleString([], {day:"2-digit", month:"short", hour:"2-digit", minute:"2-digit"}) : "-"; }
function bars(sig){ const n = sig >= 75 ? 4 : sig >= 50 ? 3 : sig >= 25 ? 2 : 1; return "\u2582\u2584\u2586\u2588".slice(0, n).padEnd(4, "\u00b7"); }
function row(parent, k, v){ const r = el("div", "row"); r.append(el("span", "k", k)); const s = el("span", "v"); if (v instanceof Node) s.append(v); else s.textContent = v; r.append(s); parent.append(r); }
function pill(text, kind){ return el("span", "pill p-" + kind, text); }
function setMsg(text, cls){ const m = $("msg"); m.textContent = text || ""; m.className = cls || ""; }

function render(st){
  last = st;
  const w = st.wifi, inet = st.internet, s = $("status"); s.replaceChildren();
  if (!w.present) row(s, w.iface, pill("no Wi-Fi device", "bad"));
  else if (w.connected) row(s, w.iface, pill("Connected", "ok"));
  else row(s, w.iface, pill("Not connected", "dim"));
  if (w.connected){
    row(s, "Network", (w.ssid || w.profile || "?") + (w.signal != null ? "  (" + w.signal + "%)" : ""));
    row(s, "Wi-Fi IP address", w.ip || "-");
    row(s, "Internet", inet.online ? pill("Online", "ok") : inet.portal ? pill("Guest sign-in needed", "warn") : pill("No internet", "bad"));
  }
  row(s, "Wi-Fi hardware (MAC) address", w.mac || "-");
  const sf = st.safety || {};
  row(s, "IP forwarding", sf.ip_forward ? pill("ON - check!", "bad") : pill("off", "ok"));
  (sf.wired || []).forEach(l => row(s, l.iface + " (wired, unchanged)", (l.ip || "no IP") + "  " + l.state));
  const portal = w.connected && inet.portal;
  $("portal").hidden = !portal;
  if (portal){ const u = inet.portal_url; $("portalLink").href = (u && /^https?:\/\//.test(u)) ? u : st.portal_fallback_url; }
  $("forget").hidden = !(w.ssid && w.managed); $("disconnect").disabled = !w.connected || !st.can_manage;
  $("manageWarn").hidden = !!st.can_manage; $("scan").disabled = !st.can_manage;

  const box = $("nets"); box.replaceChildren();
  if (!st.networks.length) box.append(el("div", "small", "No networks listed yet - press Scan."));
  st.networks.forEach(n => {
    const r = el("div", "net" + (selected && selected.ssid === n.ssid ? " sel" : ""));
    r.append(el("span", "bars", bars(n.signal)));
    r.append(el("span", "name", n.ssid));
    r.append(el("span", "small", n.open ? "open" : n.enterprise ? "802.1X" : "\u{1F512} " + n.security));
    if (n.in_use) r.append(pill("connected", "ok"));
    r.addEventListener("click", () => pick(n));
    box.append(r);
  });

  const h = st.history, hb = $("hist"); hb.replaceChildren();
  row(hb, "Current session", h.current ? dur(h.current.duration_s) + " on " + (h.current.ssid || "?") + " (since " + when(h.current.since) + ")" : "not online");
  row(hb, "Longest session", dur(h.longest_s));
  row(hb, "Ended sessions", String(h.session_count));
  row(hb, "Monitoring since", when(h.monitoring_since));
  if (h.sessions.length){
    const t = el("table"), hr = el("tr"); ["Started", "Lasted", "Network", "Ended by"].forEach(x => hr.append(el("th", "", x))); t.append(hr);
    const label = {portal: "sign-in expired", disconnected: "Wi-Fi dropped", no_internet: "internet lost"};
    h.sessions.forEach(x => { const tr = el("tr"); [when(x.start), dur(x.duration_s), x.ssid || "?", label[x.ended_by] || x.ended_by].forEach(v => tr.append(el("td", "", v))); t.append(tr); });
    hb.append(t);
  }
  $("every").textContent = st.sample_s; $("logPath").textContent = st.log_path;
}
function pick(n){
  selected = n; $("join").hidden = false; $("joinName").textContent = n.ssid;
  $("entWarn").hidden = !n.enterprise; $("pw").hidden = n.open || n.enterprise; $("joinBtn").disabled = n.enterprise || !(last && last.can_manage);
  $("pw").value = ""; if (!n.open) $("pw").focus(); if (last) render(last);
}
async function load(scan){
  try { const r = await fetch("/api/wifi" + (scan ? "?scan=1" : ""), {cache: "no-store"}); render(await r.json()); }
  catch (e) { setMsg("Cannot reach the Sentinel Wi-Fi service.", "bad"); }
}
async function act(body, label){
  if (busy) return; busy = true; setMsg(label + "\u2026");
  document.querySelectorAll("button").forEach(b => b.disabled = true);
  try {
    const r = await fetch("/api/wifi", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const j = await r.json();
    if (j.ok){ setMsg("Done.", "ok"); $("join").hidden = true; selected = null; }
    else setMsg(j.error || "Failed.", "bad");
    if (j.status) render(j.status); else await load(false);
  } catch (e) { setMsg("Cannot reach the Sentinel Wi-Fi service.", "bad"); }
  finally { busy = false; $("pw").value = ""; $("hPw").value = ""; document.querySelectorAll("button").forEach(b => b.disabled = false); if (last) render(last); }
}
$("scan").onclick = async () => { $("scanNote").textContent = "scanning\u2026"; $("scan").disabled = true; await load(true); $("scanNote").textContent = ""; };
$("joinBtn").onclick = () => selected && act({action: "connect", ssid: selected.ssid, password: $("pw").value}, "Joining " + selected.ssid);
$("pw").addEventListener("keydown", e => { if (e.key === "Enter") $("joinBtn").click(); });
$("cancel").onclick = () => { selected = null; $("join").hidden = true; if (last) render(last); };
$("hJoin").onclick = () => { const s = $("hSsid").value.trim(); if (s) act({action: "connect", ssid: s, password: $("hPw").value, hidden: true}, "Joining " + s); };
$("disconnect").onclick = () => act({action: "disconnect"}, "Disconnecting");
$("forget").onclick = () => last && last.wifi.ssid && last.wifi.managed && confirm("Forget " + last.wifi.ssid + "? The Pi will stop rejoining it.") && act({action: "forget", ssid: last.wifi.ssid}, "Forgetting");
$("recheck").onclick = () => load(false);
load(false); setInterval(() => { if (!busy) load(false); }, 5000);
</script></body></html>
"""


if __name__ == "__main__":
    sys.exit(main())
