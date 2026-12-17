"""Core logic for the No-IP DDNS updater. No GUI imports here, so the
background timer (`noip-ddns-gui --update`) runs without a display."""

import base64
import fcntl
import http.client
import ipaddress
import json
import os
import socket
import ssl
import subprocess
import threading
import time
import urllib.parse

APP_ID = "noip-ddns-gui"
VERSION = "1.0.0"
USER_AGENT = f"NoIP-DDNS-GUI Linux/{VERSION} local-build"
UPDATE_HOST = "dynupdate.no-ip.com"
UPDATE_PATH = "/nic/update"
TIMER_UNIT = "noip-ddns.timer"

_XDG_CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
_XDG_STATE = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
CONFIG_DIR = os.path.join(_XDG_CONFIG, APP_ID)
STATE_DIR = os.path.join(_XDG_STATE, APP_ID)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
LOG_FILE = os.path.join(STATE_DIR, "noip-ddns.log")
LOCK_FILE = os.path.join(STATE_DIR, "update.lock")
TIMER_DROPIN_DIR = os.path.join(_XDG_CONFIG, "systemd", "user", TIMER_UNIT + ".d")

IPV4_SERVICES = [
    "https://api.ipify.org",
    "https://ipv4.icanhazip.com",
    "https://checkip.amazonaws.com",
    "https://ifconfig.me/ip",
]
IPV6_SERVICES = [
    "https://api6.ipify.org",
    "https://ipv6.icanhazip.com",
    "https://ifconfig.me/ip",
]

DEFAULT_CONFIG = {
    "username": "",
    "password": "",
    "hostnames": [],
    "interval_minutes": 5,
    "ip_source": "auto",      # auto | interface | manual
    "interface": "",
    "manual_ip": "",
    "ipv6": False,
}

# No-IP responses that mean "stop retrying until the user fixes something".
FATAL = {
    "nohost": "Hostname not found in this No-IP account (or it is not a DDNS host).",
    "badauth": "Wrong username or password. With Google sign-in or 2FA, use a DDNS Key's username and password.",
    "badagent": "No-IP blocked this client. Please report it.",
    "!donator": "That feature needs a paid No-IP plan.",
    "abuse": "No-IP has blocked this hostname for abuse. Check your No-IP account.",
}
RESULT_TEXT = {
    "good": "Updated",
    "nochg": "Already up to date",
    "911": "No-IP server error, retrying in 30 minutes",
    **FATAL,
}

_log_lock = threading.Lock()


class DDNSError(Exception):
    pass


# ---------------------------------------------------------------- storage

def _write_private(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read_json(path, default):
    try:
        with open(path) as f:
            data = json.load(f)
        out = dict(default)
        out.update(data)
        return out
    except (OSError, ValueError):
        return dict(default)


def load_config():
    return _read_json(CONFIG_FILE, DEFAULT_CONFIG)


def save_config(cfg):
    _write_private(CONFIG_FILE, cfg)


def is_configured(cfg=None):
    cfg = cfg or load_config()
    return bool(cfg["username"] and cfg["password"] and cfg["hostnames"])


def load_state():
    return _read_json(STATE_FILE, {})


def save_state(state):
    _write_private(STATE_FILE, state)


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n"
    with _log_lock:
        try:
            os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 256 * 1024:
                with open(LOG_FILE) as f:
                    keep = f.readlines()[-1000:]
                with open(LOG_FILE, "w") as f:
                    f.writelines(keep)
            with open(LOG_FILE, "a") as f:
                f.write(line)
        except OSError:
            pass


def read_log(lines=400):
    try:
        with open(LOG_FILE) as f:
            return "".join(f.readlines()[-lines:])
    except OSError:
        return ""


# ---------------------------------------------------------------- network

def _connect(host, port, family, interface, timeout):
    last = None
    for af, st, proto, _, sa in socket.getaddrinfo(host, port, family, socket.SOCK_STREAM):
        s = socket.socket(af, st, proto)
        try:
            s.settimeout(timeout)
            if interface:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE,
                             interface.encode() + b"\0")
            s.connect(sa)
            return s
        except OSError as e:
            last = e
            s.close()
    raise last or OSError(f"could not connect to {host}")


class _Conn(http.client.HTTPSConnection):
    def __init__(self, host, family, interface, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self._family = family
        self._iface = interface

    def connect(self):
        sock = _connect(self.host, self.port, self._family, self._iface, self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def https_get(url, family=socket.AF_UNSPEC, interface="", timeout=8, headers=None):
    u = urllib.parse.urlsplit(url)
    conn = _Conn(u.hostname, family, interface, timeout)
    try:
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        hdrs = {"User-Agent": USER_AGENT}
        hdrs.update(headers or {})
        conn.request("GET", path, headers=hdrs)
        r = conn.getresponse()
        return r.status, r.read(4096).decode("utf-8", "replace")
    finally:
        conn.close()


def _valid_public(text, version):
    try:
        ip = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    if ip.version != version or not ip.is_global:
        return None
    return str(ip)


def detect_ip(cfg, version=4, interface=None):
    """Return (ip, how). Raises DDNSError if no service answers."""
    if interface is None:
        if cfg["ip_source"] == "manual" and version == 4:
            ip = _valid_public(cfg["manual_ip"], 4)
            if not ip:
                raise DDNSError(f"Manual IP '{cfg['manual_ip']}' is not a public IPv4 address")
            return ip, "manual"
        interface = cfg["interface"] if cfg["ip_source"] == "interface" else ""
    family = socket.AF_INET if version == 4 else socket.AF_INET6
    services = IPV4_SERVICES if version == 4 else IPV6_SERVICES
    errors = []
    for url in services:
        try:
            status, body = https_get(url, family, interface, timeout=6)
            ip = _valid_public(body, version) if status == 200 else None
            if ip:
                return ip, urllib.parse.urlsplit(url).hostname + (f" via {interface}" if interface else "")
            errors.append(f"{url}: unexpected answer {body.strip()[:40]!r}")
        except PermissionError:
            raise DDNSError(f"Not allowed to bind to interface '{interface}'")
        except (OSError, http.client.HTTPException) as e:
            errors.append(f"{url}: {e}")
    raise DDNSError("Could not detect public IP" +
                    (f" via {interface}" if interface else "") + ": " + "; ".join(errors[-2:]))


def list_interfaces():
    try:
        names = sorted(os.listdir("/sys/class/net"))
    except OSError:
        return []
    return [n for n in names if n != "lo"]


def default_interface():
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                p = line.split()
                if p[1] == "00000000":
                    return p[0]
    except OSError:
        pass
    return ""


def scan_interfaces(cfg):
    """Public IP as seen through the default path and each interface."""
    results = {}

    def probe(key, iface):
        try:
            results[key] = detect_ip(cfg, 4, interface=iface)[0]
        except DDNSError as e:
            results[key] = "unreachable (" + str(e).split(":")[0].replace("Could not detect public IP", "no route").strip() + ")"

    threads = [threading.Thread(target=probe, args=("(default route)", ""), daemon=True)]
    for n in list_interfaces():
        try:
            with open(f"/sys/class/net/{n}/operstate") as f:
                state = f.read().strip()
        except OSError:
            state = "unknown"
        if state == "down":
            results[n] = "down"
            continue
        threads.append(threading.Thread(target=probe, args=(n, n), daemon=True))
    for t in threads:
        t.start()
    deadline = time.time() + 30
    for t in threads:
        t.join(max(0.1, deadline - time.time()))
    for n in list_interfaces():
        results.setdefault(n, "no answer (blocked, e.g. by a VPN kill switch)")
    return dict(results)


def resolve(hostname):
    try:
        infos = socket.getaddrinfo(hostname, None, socket.AF_INET, socket.SOCK_STREAM)
        return sorted({i[4][0] for i in infos})
    except OSError:
        return []


def send_update(cfg, ipv4, ipv6=None):
    """Call the No-IP update API. Returns list of (hostname, code, ip)."""
    hosts = cfg["hostnames"]
    params = {"hostname": ",".join(hosts), "myip": ipv4}
    if ipv6:
        params["myipv6"] = ipv6
    auth = base64.b64encode(f"{cfg['username']}:{cfg['password']}".encode()).decode()
    url = f"https://{UPDATE_HOST}{UPDATE_PATH}?" + urllib.parse.urlencode(params)
    try:
        status, body = https_get(url, timeout=15, headers={"Authorization": "Basic " + auth})
    except (OSError, http.client.HTTPException) as e:
        raise DDNSError(f"Could not reach No-IP: {e}")
    lines = [l.strip() for l in body.strip().splitlines() if l.strip()]
    if status == 401 and not lines:
        lines = ["badauth"]
    if not lines:
        raise DDNSError(f"Empty answer from No-IP (HTTP {status})")
    out = []
    for i, host in enumerate(hosts):
        parts = (lines[i] if i < len(lines) else lines[-1]).split()
        out.append((host, parts[0], parts[1] if len(parts) > 1 else ""))
    return out


# ---------------------------------------------------------------- update run

def run_update(force=False, origin="timer"):
    """One update cycle. Returns a dict summarising what happened."""
    cfg = load_config()
    if not is_configured(cfg):
        return {"status": "not_configured", "message": "Not signed in"}
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _run_locked(cfg, force, origin)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def _run_locked(cfg, force, origin):
    state = load_state()
    now = time.time()
    if not force:
        if state.get("halted"):
            return {"status": "halted", "message": state.get("message", "")}
        if state.get("backoff_until", 0) > now:
            return {"status": "backoff", "message": "Waiting after No-IP server error"}

    state["last_check"] = now
    try:
        ip4, how = detect_ip(cfg, 4)
        ip6 = None
        if cfg["ipv6"]:
            try:
                ip6, _ = detect_ip(cfg, 6)
            except DDNSError as e:
                log(f"[{origin}] IPv6 not available: {e}")
    except DDNSError as e:
        state.update(status="error", message=str(e))
        save_state(state)
        log(f"[{origin}] {e}")
        return {"status": "error", "message": str(e)}

    state["current_ip"] = ip4
    state["current_ipv6"] = ip6
    state["ip_source"] = how

    if not force and state.get("status") in ("ok", "unchanged"):
        dns = resolve(cfg["hostnames"][0])
        same_ip = ip4 == state.get("last_ip") and ip6 == state.get("last_ipv6")
        dns_ok = not dns or ip4 in dns or now - state.get("last_update", 0) < 600
        if same_ip and dns_ok:
            state.update(status="unchanged", message=f"No change ({ip4})")
            save_state(state)
            return {"status": "unchanged", "message": state["message"], "ip": ip4}
        if same_ip:
            log(f"[{origin}] DNS shows {', '.join(dns)} but public IP is {ip4}; re-sending")

    try:
        results = send_update(cfg, ip4, ip6)
    except DDNSError as e:
        state.update(status="error", message=str(e))
        save_state(state)
        log(f"[{origin}] {e}")
        return {"status": "error", "message": str(e)}

    codes = {c for _, c, _ in results}
    summary = "; ".join(f"{h}: {c} {ip}".strip() for h, c, ip in results)
    fatal = [c for c in codes if c in FATAL]
    if fatal:
        msg = FATAL[fatal[0]]
        state.update(status="halted", halted=fatal[0], message=msg)
        log(f"[{origin}] STOPPED: {summary} -- {msg}")
        save_state(state)
        return {"status": "halted", "code": fatal[0], "message": msg}
    if "911" in codes:
        state.update(status="error", message=RESULT_TEXT["911"], backoff_until=now + 1800)
        log(f"[{origin}] {summary} -- backing off 30 min")
        save_state(state)
        return {"status": "error", "message": RESULT_TEXT["911"]}
    if codes <= {"good", "nochg"}:
        state.pop("halted", None)
        state.pop("backoff_until", None)
        word = "Updated" if "good" in codes else "Already up to date"
        state.update(status="ok", last_ip=ip4, last_ipv6=ip6, last_update=now,
                     message=f"{word}: {ip4}" + (f" / {ip6}" if ip6 else ""))
        log(f"[{origin}] {summary} (IP from {how})")
        save_state(state)
        return {"status": "ok", "message": state["message"], "ip": ip4}
    msg = f"Unexpected answer from No-IP: {summary}"
    state.update(status="error", message=msg)
    log(f"[{origin}] {msg}")
    save_state(state)
    return {"status": "error", "message": msg}


def clear_halt():
    state = load_state()
    for k in ("halted", "backoff_until"):
        state.pop(k, None)
    if state.get("status") == "halted":
        state["status"] = "idle"
    save_state(state)


# ---------------------------------------------------------------- systemd timer

def _systemctl(*args):
    try:
        r = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=15)
        return r.returncode, (r.stdout + r.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def timer_enabled():
    return _systemctl("is-enabled", TIMER_UNIT)[0] == 0


def set_timer(enabled, interval_minutes):
    interval = max(1, int(interval_minutes))
    os.makedirs(TIMER_DROPIN_DIR, exist_ok=True)
    with open(os.path.join(TIMER_DROPIN_DIR, "interval.conf"), "w") as f:
        f.write(f"[Timer]\n# empty value resets all monotonic triggers, so re-add both\n"
                f"OnActiveSec=\nOnActiveSec=20s\nOnUnitActiveSec={interval}min\n")
    _systemctl("daemon-reload")
    if enabled:
        rc, out = _systemctl("enable", "--now", TIMER_UNIT)
        if rc == 0:
            _systemctl("restart", TIMER_UNIT)
    else:
        rc, out = _systemctl("disable", "--now", TIMER_UNIT)
    if rc != 0:
        raise DDNSError(f"systemctl failed: {out}")


def timer_state():
    rc, out = _systemctl("show", TIMER_UNIT, "-P", "ActiveState")
    return out if rc == 0 and out else "unknown"
