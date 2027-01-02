"""Synthetic host records and live snapshot fixtures."""

from parlor_room.remote.interfaces import Auth, Binding, Contact, Grant


HOST = "h000000000001"
GRANT = Grant(HOST, "Bench", ("claude", "codex"))
AUTH = Auth(HOST, 1, "a" * 64)
BINDING = Binding("remote-chat", HOST, 1, "claude", "Lab chat", 1700000000)
CONTACT = Contact("connected", 1700000001, "test")


class FakeHostStore:
    def __init__(self, *, grants=(), bindings=(), credentials=None):
        self.grants = {grant.id: grant for grant in grants}
        self.chats = {binding.id: binding for binding in bindings}
        self.credentials = dict(credentials or {})

    def grant(self, host):
        return self.grants.get(host)

    def authenticate(self, host, key):
        return self.credentials.get((host, key))

    def binding(self, chat):
        return self.chats.get(chat)

    def bindings(self):
        return tuple(self.chats.values())


class FakeHub:
    def __init__(self):
        self.states = {}
        self.contacts = {}

    def newest(self, binding):
        return self.states.get(binding)

    def contact(self, host, revision):
        return self.contacts.get((host, revision), Contact("never_connected"))
