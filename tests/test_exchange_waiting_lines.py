"""Two sites crossing chat before and after the other site admits a member."""

import secrets
from dataclasses import replace
from functools import partial

from parlor_room.exchange import records
from parlor_room.room import store
from parlor_room.room.pipeline import Message
from parlor_room.site_config import Profile

import test_exchange_join as join


class WaitingLinesTests(join.JoinTests):
    test_two_sites_pair_talk_ask_change_keys_and_cut = None
    held = frozenset()      # the sites whose carrier does not run

    def carrier_pass(self, name):
        return name not in self.held and super().carrier_pass(name)

    def pair(self):
        self.start()
        self.invite()
        self.accept()
        self.settle()
        self.confirm("north")
        self.settle()
        self.confirm("south")
        # One pass each: the `hello` of South reaches North. South takes nothing more, so it has admitted no
        # member of North.
        self.carrier_pass("south")
        self.carrier_pass("north")
        self.held = {"south"}
        self.settle()

    def configure_members(self, *members):
        site = self.sites["north"]
        site.room = replace(site.room, members=members)
        site.settings.rooms = (site.room,)
        store.configure(tuple(site.room for site in self.sites.values()))

    def append(self, text, *, sender=None):
        site = self.sites["north"]
        role = "operator" if sender is None else "agent"
        message = Message(site.account if sender is None else sender, role, secrets.token_hex(16), text,
                          standing="shared" if sender is None else None)
        with store.transaction(site.room.id) as tx:
            self.said[text] = store.append(tx, message).seq

    def release(self):
        """South runs again: it admits the members of North, and North hears of it."""
        self.held = frozenset()
        self.settle()

    def test_chat_waits_for_first_confirmation_and_other_writers_keep_sending(self):
        self.pair()
        site = self.sites["north"]
        agent = site.room.members[0]
        renamed = replace(agent, profile=Profile("Scout", "blue"))
        extra = replace(agent, member_id="pebble", handle="draft", profile=Profile("Pebble", "blue"),
                        token_sha256=secrets.token_hex(32))
        hello, reply = "Hello South!", "The draft is ready."
        private = records.INVITATION_PREFIX + "x" * 8
        before_rename, after_rename = "The first draft is ready.", "The second draft is ready."
        new_chat, continuing = "I have a draft.", "The review is ready."
        departed, remaining = "One last draft.", "The review is done."
        say = partial(self.say, "north")
        agent_line = partial(self.append, sender=site.agent)

        def waiting(name):
            return {"state": "waiting", "why": "not_confirmed", "name": name}

        def skipped(name):
            return {"state": "not_sent", "why": "not_confirmed", "name": name}

        def rename():
            agent_line(before_rename)
            # Older rooms kept the latest confirmations but did not keep their history.
            with store.transaction(site.room.id) as tx:
                tx.execute("DELETE FROM room_meta WHERE key GLOB 'exchange_ever_confirmed:*'")
                tx.execute("UPDATE schema_versions SET version=1 WHERE module='exchange.roster'")
            self.configure_members(renamed)

        def add_writer():
            self.configure_members(renamed, extra)
            self.append(new_chat, sender=extra.member_id)
            say(continuing)

        def remove_writer():
            agent_line(departed)
            self.configure_members(extra)
            say(remaining)

        table = (
            ("first operator", partial(say, hello), (), {hello: waiting("Moss")}),
            ("two waiting writers and private chat",
             lambda: (agent_line(reply), self.append(private)), (),
             {hello: waiting("Moss"), reply: waiting("Rivet"), private: waiting("Moss")}),
            ("first confirmations", self.release, (hello, reply),
             {hello: {"state": "taken"}, reply: {"state": "taken"},
              private: {"state": "not_sent", "why": "secret"}}),
            ("new chat name after upgrade", rename, (), {before_rename: skipped("Scout")}),
            ("after the new name is admitted", self.settle, (), {before_rename: skipped("Scout")}),
            ("confirmed new name", partial(agent_line, after_rename), (after_rename,), {}),
            ("new writer beside confirmed writer", add_writer, (continuing,), {new_chat: skipped("Pebble")}),
            ("departed writer beside confirmed writer", remove_writer, (remaining,), {departed: None}),
        )
        received = []
        for step, act, crossed, expected in table:
            with self.subTest(step=step):
                act()
                self.settle()
                received.extend(crossed)
                self.assertEqual([row["body"] for row in self.messages("south")], received)
                outbound = self.page("north")["exchange"]["outbound"]
                self.assertEqual({text: outbound.get(str(self.said[text])) for text in expected}, expected)
                held = {self.said[text] for text, entry in expected.items()
                        if entry is None or entry["state"] in ("waiting", "not_sent")}
                self.assertTrue(held.isdisjoint(row["seq"] for row in self.outbox("north")))
