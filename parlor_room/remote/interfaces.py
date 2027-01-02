"""Records and read-only interfaces shared by the listener and session views."""

from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class Grant:
    id: str
    label: str
    providers: tuple[str, ...]
    max_chats: int = 4


@dataclass(frozen=True)
class Auth:
    host: str
    revision: int
    key_digest: str = field(repr=False)


@dataclass(frozen=True)
class Binding:
    id: str
    host: str
    revision: int
    provider: str
    label: str
    enrolled: int


@dataclass(frozen=True)
class Contact:
    state: str
    last_contact: int | None = None
    release: str | None = None
    clock_differs: int | None = None


class HostStore(Protocol):
    """Read the current grants and bindings, including after a durable revocation."""

    def grant(self, host: str) -> Grant | None: ...
    def authenticate(self, host: str, key: str) -> Auth | None: ...
    def binding(self, chat: str) -> Binding | None: ...
    def bindings(self) -> tuple[Binding, ...]: ...


class Hub(Protocol):
    """The live snapshot and contact for an exact, current host revision."""

    def newest(self, binding: Binding) -> dict | None: ...
    def contact(self, host: str, revision: int) -> Contact: ...
