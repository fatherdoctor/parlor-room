"""The one-to-one session model and the room settings, moved from server.py with no change in behavior."""

import ipaddress
import json
import threading
import time
from urllib.parse import urlsplit

from .access import Access
from .codex_adapter import CodexAdapter
from .codex_read_bridge import CodexBridgeAdapter
from .registry import Registry, parse_grants
from .site_config import load_site_config
from .snapshot import Adapter, Snapshot
from .transcript import TRANSCRIPT_FORMATS, TranscriptAdapter
from .windows_codex import PipeCodexAdapter


PRIVATE_NETS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")))


def codex_session(config):
    if "read_pipe" in config:
        if config.get("send") is True or config.get("approvals") is True:
            raise ValueError("The Windows Codex link only reads")
        return PipeCodexAdapter(config["read_pipe"])
    if "read_socket" in config:
        if config.get("approvals") is True:
            raise ValueError("A Codex owner socket cannot send approval decisions")
        return CodexBridgeAdapter(config["read_socket"], config["owner_uid"])
    return CodexAdapter(config["socket"], config["thread"], allow_send=config.get("send") is True,
                        allow_approvals=config.get("approvals") is True, owner_uid=config.get("owner_uid"))


def transcript_session(config):
    endpoint = config["input_socket"] if config.get("send") is True else None
    return TranscriptAdapter(config["transcript"], endpoint, provider=config["provider"],
                             input_uid=config.get("input_uid"), owner_process=config.get("owner_process"),
                             owner_uid=config.get("owner_uid"))


ADAPTERS = {"codex": codex_session, **dict.fromkeys(TRANSCRIPT_FORMATS, transcript_session)}


class Session:
    def __init__(self, config):
        self.id = config["id"]
        self.label = config["label"]
        self.provider = config["provider"]
        self.send_enabled = config.get("send") is True
        factory = ADAPTERS.get(self.provider)
        if factory is None:
            raise ValueError("Unknown provider")
        self.adapter: Adapter = factory(config)
        self.approvals_enabled = self.adapter.supports_approvals and config.get("approvals") is True
        self.lock = threading.RLock()
        self.cached = b""
        self.refreshed = 0
        self.last_activity = 0

    def description(self):
        return {"id": self.id, "label": self.label, "provider": self.provider,
                "send": self.send_enabled, "approvals": self.approvals_enabled,
                "multiline": self.adapter.multiline}

    def summary(self):
        snapshot = json.loads(self.snapshot())
        return {"status": snapshot["status"],
                "working": snapshot.get("phase") == "busy" or bool(snapshot.get("controls", {}).get("active")),
                "pending": len(snapshot["pending"]),
                "lastActivity": snapshot["last_activity"]}

    def read(self):
        try:
            result = self.adapter.snapshot()
        except (OSError, RuntimeError, ValueError):
            result = Snapshot(events=[], pending=[], status="Provider unavailable", send=False,
                              generation=None, delivery=None)
        if not self.approvals_enabled:
            result["pending"] = []
        result["send"] = self.send_enabled and result.get("send", False)
        if not result["send"]:
            result.pop("controls", None)
        elif "controls" in result:
            controls = result["controls"]
            result["controls"] = {key: controls[key] for key in ("active", "stop") if key in controls}
        return result

    def snapshot(self):
        with self.lock:
            if not self.cached or time.monotonic() - self.refreshed >= 1:
                result = self.read()
                timestamps = [result.get("turn_started_at")]
                timestamps.extend(event.get("timestamp") for event in result["events"] if isinstance(event, dict))
                recent = (stamp for stamp in timestamps if type(stamp) is int and 0 < stamp <= 8_640_000_000_000)
                self.last_activity = max(self.last_activity, max(recent, default=0))
                result["last_activity"] = self.last_activity or None
                self.cached = json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode()
                self.refreshed = time.monotonic()
            return self.cached

    def send(self, message, generation):
        if not self.send_enabled:
            raise ValueError("Send from the terminal")
        with self.lock:
            self.adapter.send(message, generation)
            self.refreshed = 0

    def control(self, action, token, generation, message=None):
        if not self.send_enabled or action != "stop" or message is not None:
            raise ValueError("Use the terminal controls")
        with self.lock:
            self.adapter.control(action, token, generation)
            self.refreshed = 0

    def decide(self, request_id, decision):
        if not self.approvals_enabled:
            raise ValueError("Answer in the terminal")
        with self.lock:
            self.adapter.decide(request_id, decision)
            self.refreshed = 0


class Settings:
    def __init__(self, config):
        config, self.site = load_site_config(config)
        values = config.get("binds", [config.get("bind")])
        if not isinstance(values, list) or not 1 <= len(values) <= 4 or len(set(values)) != len(values):
            raise ValueError("Configure one to four explicit addresses")
        self.binds = tuple(map(ipaddress.ip_address, values))
        if any(not (address.is_loopback or any(address in network for network in PRIVATE_NETS)) for address in self.binds):
            raise ValueError("Bind to an explicit private or loopback address")
        self.port = config["port"]
        if type(self.port) is not int or not 0 <= self.port <= 65535:
            raise ValueError("The port is a whole number from 0 to 65535")
        self.clients = tuple(map(ipaddress.ip_network, config["clients"]))
        if not self.clients or any(not (net.is_loopback or any(
                net.version == allowed.version and net.subnet_of(allowed) for allowed in PRIVATE_NETS
        )) for net in self.clients):
            raise ValueError("Allow only explicit private or loopback client ranges")
        self.hosts = frozenset(config["hosts"])
        if not self.hosts or any(urlsplit(f"//{host}").netloc != host or "@" in host for host in self.hosts):
            raise ValueError("Configure exact allowed Host headers")
        self.certificate = config.get("certificate")
        self.private_key = config.get("private_key")
        if bool(self.certificate) != bool(self.private_key):
            raise ValueError("TLS requires both certificate and key")
        if not self.certificate and any(not address.is_loopback for address in self.binds) and config.get("allow_private_http_trial") is not True:
            raise ValueError("Private HTTP requires explicit trial configuration")
        self.scheme = "https" if self.certificate else "http"
        self.enrollment_uid = config.get("enrollment_uid")
        if self.enrollment_uid is not None and (type(self.enrollment_uid) is not int or self.enrollment_uid <= 0):
            raise ValueError("Configure an unprivileged enrollment UID")
        self.access = Access(config["access_file"])
        self.static_sessions = {}
        for row in config["sessions"]:
            session = Session(row)
            self.static_sessions[session.id] = session
        self.registry = Registry(parse_grants(config.get("registrations")), self.static_sessions, Session)

    @property
    def sessions(self):
        """The configured sessions, then the ones owners linked at run time; read again at most once a second."""
        return {**self.static_sessions, **self.registry.current()}
