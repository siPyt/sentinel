import importlib.util
import io
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO / "scripts" / "sentinel_wifi.py"
HELPER_PATH = REPO / "scripts" / "sentinel-wifi"


def _load_module():
    spec = importlib.util.spec_from_file_location("sentinel_wifi", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sw = _load_module()


def test_nm_split_and_parse_networks():
    assert sw.nm_split(r"*:Cafe\:Guest\\1:62:WPA2") == ["*", r"Cafe:Guest\1", "62", "WPA2"]

    raw = "\n".join(
        [
            " :M-GUEST:45:--",
            "*:M-GUEST:78:",
            " :Corp-8021X:90:WPA2 802.1X",
            " :LabNet:65:WPA2",
            " :LabNet:82:WPA2",
            " :::WPA2",  # blank SSID ignored
        ]
    )
    nets = sw.parse_networks(raw)
    assert [n["ssid"] for n in nets] == ["M-GUEST", "Corp-8021X", "LabNet"]
    assert nets[0]["in_use"] is True and nets[0]["open"] is True and nets[0]["signal"] == 78
    assert nets[1]["enterprise"] is True and nets[1]["open"] is False
    assert nets[2]["signal"] == 82


def test_valid_ssid():
    assert sw.valid_ssid("M-GUEST") is True
    assert sw.valid_ssid("Cafe 5G") is True
    assert sw.valid_ssid("") is False
    assert sw.valid_ssid("-bad") is False
    assert sw.valid_ssid("bad\nssid") is False
    assert sw.valid_ssid("a" * 33) is False


def test_wifi_log_records_transitions_and_builds_sessions(tmp_path):
    log_file = tmp_path / "wifi_log.jsonl"
    log = sw.WifiLog(log_file)

    assert log.record(sw.STATE_DISCONNECTED, "", now=100.0) is True
    assert log.record(sw.STATE_PORTAL, "M-GUEST", now=110.0) is True
    assert log.record(sw.STATE_PORTAL, "M-GUEST", now=140.0) is False  # unchanged -> not rewritten
    assert log.record(sw.STATE_ONLINE, "M-GUEST", now=200.0) is True
    assert log.record(sw.STATE_ONLINE, "M-GUEST", now=230.0) is False
    assert log.record(sw.STATE_PORTAL, "M-GUEST", now=500.0) is True  # 300 s online session
    assert log.record(sw.STATE_ONLINE, "M-GUEST", now=600.0) is True  # current session

    # Corrupt line should be skipped cleanly on re-read
    with open(log_file, "a", encoding="utf-8") as f:
        f.write("{not-json\n")
    log2 = sw.WifiLog(log_file)
    hist = log2.history(now=750.0)

    assert hist["session_count"] == 1
    assert hist["sessions"][0]["duration_s"] == 300
    assert hist["sessions"][0]["ended_by"] == sw.STATE_PORTAL
    assert hist["current"] == {"ssid": "M-GUEST", "since": 600.0, "duration_s": 150}
    assert hist["longest_s"] == 300
    assert hist["monitoring_since"] == 100.0
    assert hist["last_state"] == {"state": sw.STATE_ONLINE, "ssid": "M-GUEST", "since": 600.0}


def test_wifi_conn_distinguishes_managed_vs_unmanaged_profile(tmp_path):
    log = sw.WifiLog(tmp_path / "wifi_log.jsonl")
    nm_out = "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:M-GUEST\n"

    with (
        patch.object(sw, "run", return_value=(0, nm_out, "")),
        patch.object(sw, "_ipv4", return_value="10.170.16.135/22"),
        patch.object(sw, "_read", return_value="2c:cf:67:aa:bb:cc"),
        patch.object(sw, "list_networks", return_value=[{"ssid": "M-GUEST", "signal": 70, "in_use": True}]),
        patch.object(sw, "check_internet", return_value={"online": False, "portal": True, "portal_url": ""}),
        patch.object(sw, "wired_links", return_value=[{"iface": "eth0", "state": "up", "ip": "192.168.1.40/24"}]),
        patch("os.path.exists", return_value=True),
    ):
        st = sw.get_status(log)
        assert st["wifi"]["ssid"] == "M-GUEST"
        assert st["wifi"]["profile"] == "M-GUEST"
        assert st["wifi"]["managed"] is False

    nm_managed = "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:sentinel-wifi-M-GUEST\n"
    with (
        patch.object(sw, "run", return_value=(0, nm_managed, "")),
        patch.object(sw, "_ipv4", return_value="10.170.16.135/22"),
        patch.object(sw, "_read", return_value="2c:cf:67:aa:bb:cc"),
        patch("os.path.exists", return_value=True),
    ):
        cur = sw.wifi_conn()
        assert cur["ssid"] == "M-GUEST"
        assert cur["managed"] is True


def test_check_internet_probe_states():
    class _Resp:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _Opener:
        def __init__(self, outcome):
            self.outcome = outcome

        def open(self, *_a, **_k):
            if isinstance(self.outcome, BaseException):
                raise self.outcome
            return _Resp(self.outcome)

    with patch.object(sw.urllib.request, "build_opener", return_value=_Opener(204)):
        assert sw.check_internet() == {"online": True, "portal": False, "portal_url": ""}

    err_302 = urllib.error.HTTPError(
        sw.PROBE_URL, 302, "Found", {"Location": "https://portal.example.com/login"}, io.BytesIO(b"")
    )
    with patch.object(sw.urllib.request, "build_opener", return_value=_Opener(err_302)):
        assert sw.check_internet() == {
            "online": False,
            "portal": True,
            "portal_url": "https://portal.example.com/login",
        }

    with patch.object(sw.urllib.request, "build_opener", return_value=_Opener(OSError("no route"))):
        assert sw.check_internet() == {"online": False, "portal": False, "portal_url": ""}


def test_post_action_validation_and_stdin_password():
    with patch("os.path.exists", return_value=False):
        res = sw.post_action({"action": "connect", "ssid": "M-GUEST"})
        assert res["ok"] is False and "install-wifi.sh" in res["error"]

    with patch("os.path.exists", return_value=True):
        assert sw.post_action({"action": "bogus"})["ok"] is False
        assert sw.post_action({"action": "connect", "ssid": "-bad"})["ok"] is False
        assert sw.post_action({"action": "connect", "ssid": "Lab", "password": "short"})["ok"] is False

        calls = []

        def fake_run(cmd, timeout=6, input_text=None):
            calls.append((cmd, input_text))
            return 0, "ok", ""

        with patch.object(sw, "run", side_effect=fake_run):
            ok = sw.post_action({"action": "connect", "ssid": "LabNet", "password": "supersecret", "hidden": True})
            assert ok == {"ok": True}
            assert calls[0][0] == ["sudo", "-n", sw.HELPER, "connect", "LabNet", "hidden"]
            assert "supersecret" not in " ".join(calls[0][0])
            assert calls[0][1] == "supersecret\n"


class _FakeSocket:
    def __init__(self, raw_request: bytes):
        self._r = io.BytesIO(raw_request)
        self._w = io.BytesIO()

    def makefile(self, mode, *_a, **_k):
        return self._r if "r" in mode else self._w

    def sendall(self, data: bytes):
        self._w.write(data)

    def setsockopt(self, *_a, **_k):
        pass


def _http_call(handler_cls, port: int, method: str, path: str, headers: dict[str, str], body: bytes = b""):
    hdrs = {"Host": f"127.0.0.1:{port}", **headers}
    if body:
        hdrs.setdefault("Content-Length", str(len(body)))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    sock = _FakeSocket(head.encode("utf-8") + body)
    handler_cls(sock, ("127.0.0.1", 50000), SimpleNamespace(server_address=("127.0.0.1", port)))
    raw_resp = sock._w.getvalue()
    raw_headers, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    status_line = raw_headers.split(b"\r\n", 1)[0].decode("ascii")
    status_code = int(status_line.split()[1])
    return status_code, raw_headers.decode("ascii"), resp_body


def test_http_handler_serves_offline_page_and_enforces_host_and_origin(tmp_path):
    log = sw.WifiLog(tmp_path / "wifi_log.jsonl")
    port = 8082
    handler_cls = sw.make_handler(log, port)
    base = f"http://127.0.0.1:{port}"

    fake_status = {
        "wifi": {"iface": "wlan0", "present": True, "connected": True, "profile": "sentinel-wifi-M-GUEST",
                 "ssid": "M-GUEST", "managed": True, "ip": "10.170.16.135", "signal": 75, "mac": "aa:bb:cc:dd:ee:ff"},
        "networks": [],
        "internet": {"online": False, "portal": True, "portal_url": ""},
        "portal_fallback_url": sw.PORTAL_FALLBACK_URL,
        "history": log.history(),
        "safety": {"ip_forward": False, "wired": []},
        "can_manage": True,
        "sample_s": 30.0,
        "log_path": str(log.path),
        "ts": 1.0,
    }

    with (
        patch.object(sw, "get_status", return_value=fake_status),
        patch.object(sw, "sample", return_value=(sw.STATE_PORTAL, "M-GUEST")),
        patch.object(sw, "post_action", return_value={"ok": True}),
    ):
        code, hdrs, body = _http_call(handler_cls, port, "GET", "/", {})
        page = body.decode("utf-8")
        assert code == 200
        assert "X-Frame-Options: DENY" in hdrs
        assert "Sentinel Wi-Fi" in page
        assert not re.search(r"(src|href)\s*=\s*[\"']https?://", page) and "@import" not in page

        code, _, body = _http_call(handler_cls, port, "GET", "/api/wifi", {})
        got = json.loads(body)
        assert code == 200
        assert got["wifi"]["ssid"] == "M-GUEST" and got["internet"]["portal"] is True

        # Bad Host header rejected (DNS-rebinding protection)
        code, _, _ = _http_call(handler_cls, port, "GET", "/api/wifi", {"Host": f"evil.example:{port}"})
        assert code == 403

        # Cross-origin POST rejected
        code, _, _ = _http_call(
            handler_cls,
            port,
            "POST",
            "/api/wifi",
            {"Content-Type": "application/json", "Origin": "http://evil.example"},
            b'{"action":"disconnect"}',
        )
        assert code == 403

        # Non-JSON POST rejected
        code, _, _ = _http_call(
            handler_cls,
            port,
            "POST",
            "/api/wifi",
            {"Content-Type": "application/x-www-form-urlencoded", "Origin": base},
            b"action=disconnect",
        )
        assert code == 415

        # Same-origin JSON POST succeeds and records transition immediately
        code, _, body = _http_call(
            handler_cls,
            port,
            "POST",
            "/api/wifi",
            {"Content-Type": "application/json", "Origin": base},
            b'{"action":"disconnect"}',
        )
        resp = json.loads(body)
        assert code == 200
        assert resp["ok"] is True
        assert resp["status"]["wifi"]["ssid"] == "M-GUEST"
        assert len(log.read()) == 1


def test_helper_script_and_install_files_are_present():
    text = HELPER_PATH.read_text(encoding="utf-8")
    assert 'PREFIX="sentinel-wifi-"' in text
    assert "overlaps_other_link()" in text
    assert "192.168.1.x" in text

    unit = (REPO / "systemd" / "sentinel-wifi.service").read_text(encoding="utf-8")
    assert "User=sentinel-wifi" in unit
    assert "StateDirectory=sentinel-wifi" in unit
    assert not re.search(r"^\s*NoNewPrivileges\s*=", unit, re.MULTILINE)  # sudo needs privilege elevation

    installer = (REPO / "scripts" / "install-wifi.sh").read_text(encoding="utf-8")
    assert "visudo -cf /etc/sudoers.d/sentinel-wifi" in installer
    assert "sentinel-wifi.service" in installer

    deploy = (REPO / "scripts" / "deploy-wifi-to-pi.ps1").read_text(encoding="utf-8")
    assert "sentinel-wifi-bundle" in deploy
    assert "install-wifi.sh" in deploy
