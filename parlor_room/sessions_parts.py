"""The parts of the session model that `sessions.py` holds beside `AwaySession`, `Session` and `Settings`: the two
wait limits, the browser views of a remote site, the private networks, the time and message helpers, the provider
factories and the `ADAPTERS` table. They moved whole out of `sessions.py` so that each file stays at most 600 working
lines; every name of this file still imports from `parlor_room.sessions` as well."""

import ipaddress
import sys
import threading

# `_from_sessions` finds the four adapters by name in `globals()`.
from .codex_adapter import CodexAdapter  # noqa: F401
from .codex_read_bridge import CodexBridgeAdapter  # noqa: F401
from .transcript import TRANSCRIPT_FORMATS, TranscriptAdapter  # noqa: F401
from .windows_codex import PipeCodexAdapter  # noqa: F401


def _from_sessions(name):
    """Resolve `name` through `parlor_room.sessions` when loaded so test patches on the old module still reach
    the moved functions here."""
    module = sys.modules.get(f"{__package__}.sessions" if __package__ else "sessions")
    return getattr(module, name) if module is not None and hasattr(module, name) else globals()[name]


# A state that was read longer ago than this says nothing about now.
WORKING_SECONDS = 10
# The longest wait of a caller for a slow provider: for a snapshot, and for the lock of a send, stop, decision or page.
SNAPSHOT_WAIT_SECONDS = 2

_remote_views_lock = threading.RLock()


def remote_views(settings, blocked=()):
    """Current browser-only views; never add these to the local session registry."""
    service = getattr(settings, "remote_service", None)
    if service is None:
        return {}
    from .remote.adapter import views
    with _from_sessions("_remote_views_lock"):
        return views(service, set(blocked))


def listed_remote(settings, local, rooms):
    """The remote views that the chat list shows beside these sessions and rooms: an ID that is in use here is none."""
    if getattr(settings, "remote_service", None) is None:
        return {}
    return _from_sessions("remote_views")(
        settings, set(getattr(settings, "all_sessions", local)) | set(local)
        | {room.id for room in rooms} | {room.id for room in getattr(settings, "rooms", ())})


PRIVATE_NETS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")))


def seconds(value):
    """A time of a snapshot in seconds, or 0 when the value is none."""
    return value if type(value) is int and 0 < value <= 8_640_000_000_000 else 0


def replies(events):
    """The messages of the agent among the events, oldest first: what it says and the pictures that it shows. Steps,
    thinking, notices, peer messages and the person's messages are none."""
    return [event for event in events if isinstance(event, dict) and (
        event.get("kind") == "picture" or event.get("kind") == "message" and event.get("role") == "assistant")]


def new_replies(events, message_id, at):
    """The messages of the agent after the one that a device showed last: its `id` and its time `at`. When the events do
    not hold it (another conversation, or the list went on past it) the time tells, and a message without one is not
    counted."""
    messages = _from_sessions("replies")(events)
    for index, message in enumerate(messages):
        if message.get("id") == message_id:
            return len(messages) - index - 1
    return sum(_from_sessions("seconds")(message.get("timestamp")) > at for message in messages)


def codex_session(config):
    if "read_pipe" in config:
        if config.get("send") is True or config.get("approvals") is True:
            raise ValueError("The Windows Codex link only reads")
        return _from_sessions("PipeCodexAdapter")(config["read_pipe"])
    if "read_socket" in config:
        return _from_sessions("CodexBridgeAdapter")(config["read_socket"], config["owner_uid"],
                                                   allow_approvals=config.get("approvals") is True)
    return _from_sessions("CodexAdapter")(
        config["socket"], config["thread"], allow_send=config.get("send") is True,
        allow_approvals=config.get("approvals") is True, owner_uid=config.get("owner_uid"))


def transcript_session(config):
    endpoint = config["input_socket"] if config.get("send") is True else None
    return _from_sessions("TranscriptAdapter")(
        config["transcript"], endpoint, provider=config["provider"],
        input_uid=config.get("input_uid"), owner_process=config.get("owner_process"),
        owner_uid=config.get("owner_uid"))


ADAPTERS = {"codex": codex_session, **dict.fromkeys(TRANSCRIPT_FORMATS, transcript_session)}
