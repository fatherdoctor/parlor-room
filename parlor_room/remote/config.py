"""Validate the opt-in configuration for the private remote listener."""

import ipaddress
import posixpath
from dataclasses import dataclass

from ..registry import PROVIDERS, absolute
from ..site_config import MAX_NAME
from . import interfaces, protocol


# The strict keys of the block. `port` and `hosts` have defaults; `next_certificate` is optional or null;
# the rest are required. `hosts` holds the configured remote grants.
_KEYS = frozenset({"binds", "port", "clients", "certificate", "private_key", "next_certificate",
                   "state_file", "hosts"})
_DEFAULT_PORT = 8448
_ROW_KEYS = frozenset({"id", "label", "providers", "max_chats", "send", "member", "approvals"})
# The switches of a grant row. The family is read-only by construction, so each of them exists only to be
# turned off explicitly: `false` is the one value it may hold.
_OFF_KEYS = ("send", "member", "approvals")


@dataclass(frozen=True)
class RemoteConfig:
    binds: tuple
    port: int
    clients: tuple
    certificate: str
    private_key: str
    next_certificate: str | None
    state_file: str
    grants: tuple


def parse(config):
    """The checked `remote` block of one console configuration, or None when the key is absent.

    Every refusal is a ValueError that names the reason and never repeats a value of the file. The binds
    and the clients take the same network set as `sessions.Settings`; that set is imported here at call
    time, because Settings imports this module and the two must not form a cycle at import time.
    """
    if not isinstance(config, dict) or "remote" not in config:
        return None
    raw = config["remote"]
    if not isinstance(raw, dict):
        raise ValueError("The remote block must be a JSON object")
    if set(raw) - _KEYS:
        raise ValueError("The remote block holds only " + ", ".join(sorted(_KEYS)))
    port = raw.get("port", _DEFAULT_PORT)
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("The remote port is a whole number from 0 to 65535")
    binds = _binds(raw.get("binds"), port, config)
    clients = _clients(raw.get("clients"))
    certificate = _required(raw, "certificate", "The remote certificate")
    private_key = _required(raw, "private_key", "The remote private key")
    state_file = _required(raw, "state_file", "The remote state file")
    next_certificate = None if raw.get("next_certificate") is None else \
        absolute(raw["next_certificate"], "The next remote certificate")
    _one_folder(certificate, private_key, next_certificate, state_file, config)
    grants = _grants(raw.get("hosts", []))
    return RemoteConfig(binds=binds, port=port, clients=clients, certificate=certificate,
                        private_key=private_key, next_certificate=next_certificate, state_file=state_file,
                        grants=grants)


def _binds(raw, port, config):
    """Explicit, unique, numeric private or loopback addresses, and no listener on the primary's address
    and port: the two would never both bind."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 4:
        raise ValueError("Configure one to four explicit remote bind addresses")
    addresses = []
    for value in raw:
        if not isinstance(value, str) or "%" in value:
            raise ValueError("Each remote bind is an explicit numeric address")
        try:
            address = ipaddress.ip_address(value)
        except ValueError:
            raise ValueError("Each remote bind is an explicit numeric address") from None
        if not (address.is_loopback or any(address in network for network in _networks())):
            raise ValueError("Bind the remote listeners to explicit private or loopback addresses")
        addresses.append(address)
    if len(set(addresses)) != len(addresses):
        raise ValueError("Each remote bind needs its own address")
    if port and port == config.get("port"):
        raise ValueError("Use a separate port for the remote listener")
    return tuple(addresses)


def _clients(raw):
    """The same rules as the clients of `sessions.Settings`: explicit numeric private or loopback masks,
    never a wildcard and never a range broader than the private set."""
    if not isinstance(raw, list) or not raw:
        raise ValueError("Configure the remote clients as a list of network masks")
    networks = []
    for value in raw:
        if not isinstance(value, str) or "%" in value:
            raise ValueError("Each remote client is an explicit network mask")
        try:
            net = ipaddress.ip_network(value)
        except ValueError:
            raise ValueError("Each remote client is an explicit network mask") from None
        if not (net.is_loopback or any(net.version == allowed.version and net.subnet_of(allowed)
                                       for allowed in _networks())):
            raise ValueError("Allow only explicit private or loopback client ranges")
        networks.append(net)
    return tuple(networks)


def _required(raw, key, what):
    if key not in raw:
        raise ValueError(f"The remote block needs {what}")
    return absolute(raw[key], what)


def _one_folder(certificate, private_key, next_certificate, state_file, config):
    """The remote TLS files and the state file: distinct from each other, all in one folder, and none of
    them a path of the browser site (its certificate, its key or its access file). Whether the folder is
    private is checked later in runtime, when the listener starts."""
    given = [certificate, private_key, state_file] + ([next_certificate] if next_certificate else [])
    spelled = [posixpath.normpath(path) for path in given]
    if len(set(spelled)) != len(spelled):
        raise ValueError("The remote certificate, key and state file need distinct paths")
    browser = {posixpath.normpath(path) for path in (config.get("certificate"), config.get("private_key"),
               config.get("access_file")) if isinstance(path, str)}
    if set(spelled) & browser:
        raise ValueError("The remote files need paths of their own, not the browser site's")
    if len({posixpath.dirname(path) for path in spelled}) != 1:
        raise ValueError("The remote files need one folder of their own")


def _grants(raw):
    if not isinstance(raw, list):
        raise ValueError("Configure the remote grants as a list")
    if len(raw) > protocol.MAX_GRANTS:
        raise ValueError(f"The remote family holds at most {protocol.MAX_GRANTS} grants")
    grants = tuple(_grant(row) for row in raw)
    if len({grant.id for grant in grants}) != len(grants):
        raise ValueError("Each remote grant needs its own ID")
    return grants


def _grant(raw):
    if not isinstance(raw, dict) or set(raw) - _ROW_KEYS:
        raise ValueError("A remote grant holds only " + ", ".join(sorted(_ROW_KEYS)))
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not protocol.HOST_ID.fullmatch(identifier):
        raise ValueError("A remote grant ID is h and 12 lower-case hex digits")
    label = raw.get("label")
    if (not isinstance(label, str) or not 0 < len(label) <= MAX_NAME or label != label.strip()
            or not label.isprintable()):
        raise ValueError(f"A remote grant label is 1 to {MAX_NAME} printable characters with no outer spaces")
    providers = raw.get("providers")
    if (not isinstance(providers, list) or not providers
            or any(not isinstance(item, str) or item not in PROVIDERS for item in providers)
            or len(set(providers)) != len(providers)):
        raise ValueError(f"A remote grant names one or more providers from: {', '.join(PROVIDERS)}")
    chats = raw.get("max_chats", 4)
    if type(chats) is not int or not 1 <= chats <= protocol.MAX_CHATS_PER_GRANT:
        raise ValueError(f"A remote grant allows 1 to {protocol.MAX_CHATS_PER_GRANT} chats")
    for key in _OFF_KEYS:
        if key in raw and raw[key] is not False:
            raise ValueError(f"A remote grant can hold {key} only as false")
    return interfaces.Grant(identifier, label, tuple(providers), chats)


def _networks():
    """The private networks of `sessions.Settings`, imported at call time: Settings imports this module,
    so a top-level import here would form a cycle."""
    from ..sessions import PRIVATE_NETS
    return PRIVATE_NETS
