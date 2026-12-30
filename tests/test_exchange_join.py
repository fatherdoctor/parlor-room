"""The join of the exchange room: two real sites in one process (docs/designs/v05-exchange-room.md, section 8,
task J4).

North and South each have a room of their own in the real store, with their own database, access record, pairing
file and carrier socket. Every module is the real one. A small loop in this file is the carrier: it asks the socket
of a site for `need`, hands in what the other site pushed (`tip`, `in`), reads what this site numbered (`out`), says
`published` and reports with `status`. What a site pushed is kept in a dict of this file, where a repository would
be.

One table holds the steps. After each step the loop runs until both sites are at rest, and the row is compared with
the pairing file, the streams of `need`, the envelopes that the step numbered and the answer of the status route.

The clock of the rooms is the clock of the computer plus a number that the test raises, so a receipt is due in each
step. The wake controller gets no signal: no agent runs here, and an ask is read from its trigger. The pairing file is
read only outside a transaction of the room, so the test never holds the two locks in another order than the modules.
Every site, member and message is invented, and the values of a pairing are made at run time.
"""

import contextlib
import io
import json
import os
import secrets
import socket
import tempfile
import time
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch

from parlor_room.exchange import api, api_members, api_settings, carrier_socket, keys, records, retention
from parlor_room.room import pipeline, store, wake
from parlor_room.room.pipeline import PostContext, Principal
from parlor_room.routes import Request
from parlor_room.sessions import Settings
from parlor_room.room.roster import ExchangeRoster, Roster
from parlor_room.site_config import Profile, RoomConfig, RoomExchange, RoomMember


# The site slug -> the room ID, the name of its operator in the room, and its one agent: ID, handle and chat name.
SITES = {"north": ("room-north", "Moss", "rivet", "review", "Rivet"),
         "south": ("room-south", "Kite", "juniper", "notes", "Juniper")}
PARTNER = {"north": "south", "south": "north"}

PLAN = "The plan for the week is ready."
ANSWER = "Thank you, it reads well."
ASK = "@review please look at the plan."
OVER = "One more line about the plan."
LATE = "A line that is written after the cut."
LOCAL = "A line for this site alone."


class Shown(NamedTuple):
    """What one site shows after a step."""

    pairing: tuple      # the state, the epoch, and whether the partner is pinned
    streams: tuple      # (epoch, state) of each stream of `need`
    numbered: tuple     # the types of the envelopes that the step numbered, sorted
    page: tuple         # the state and the link of the status route, and the kind of the open confirmation


def shown_as(state, link, numbered=(), pending=None, epoch=1, pinned=True):
    streams = () if not pinned else ((1, "open"),) if epoch == 1 else ((1, "closed"), (2, "open"))
    return Shown((state, epoch, pinned), streams, tuple(sorted(numbered)), (state, link, pending))


class JoinTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="join-")))
        # The audit records of the inbox and of the socket go to the error output.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(wake.Controller, "signal"))
        self.ahead = 0
        self.enterContext(patch.object(store, "CLOCK", lambda: time.time() + self.ahead))
        self.sites = {}
        for name, (room_id, operator, agent, handle, chat_name) in SITES.items():
            folder = base / name
            folder.mkdir(mode=0o700)
            settings = Settings(dict(binds=["127.0.0.1"], port=0, hosts=["parlor-room.test"],
                                     clients=["127.0.0.1/32"], access_file=str(folder / "access.json"), sessions=[]))
            block = RoomExchange(name, "shared", str(folder / "pair"), str(folder / "carrier.sock"), os.getuid(),
                                 operator)
            # A runner can be asked without a session that is listed.
            member = RoomMember(None, handle, secrets.token_hex(32), member_id=agent, kind="runner", uid=1001,
                                label=chat_name, profile=Profile(chat_name, "blue"))
            room = RoomConfig(room_id, operator, str(folder / "data" / "room.db"), str(folder / "room.sock"),
                              (member,), kind="shared", exchange=block)
            settings.rooms = (room,)
            settings.access.issue()
            account = settings.access.read()["accounts"][0]["id"]
            self.sites[name] = SimpleNamespace(settings=settings, room=room, agent=agent, account=account)
        self.addCleanup(store.configure, ())
        self.servers = self.enterContext(contextlib.ExitStack())
        self.pushed = {name: {} for name in SITES}      # site -> pair -> (epoch, n) -> the offer of one envelope
        self.told = {}                                  # site -> the answers of its last carrier pass
        self.counted = dict.fromkeys(SITES, 0)          # site -> its numbered envelopes at the step before
        self.said = {}                                  # the text of a message -> its `seq` where it was written

    # --- The two sites ---

    def start(self):
        """The start of both servers: the rooms of the store, then for each site its exchange and its socket."""
        store.configure(tuple(site.room for site in self.sites.values()))
        for site in self.sites.values():
            self.servers.enter_context(carrier_socket.running(site.settings))

    def terminal(self, name):
        """The pairing file as a command at the terminal of this site opens it."""
        room = self.sites[name].room
        block = room.exchange
        return keys.Keys(block.pair_file, room.id, block.site_slug, block.operator_name)

    def call(self, name, handler, role="owner", **body):
        """One request of the page of this site to one handler, after the checks of the server."""
        site = self.sites[name]
        return handler(Request(settings=site.settings, query={"room": [site.room.id]},
                               body={"room": site.room.id, **body}, device=SimpleNamespace(role=role)))

    def page(self, name):
        answer = self.call(name, api.status)
        self.assertEqual(answer.code, 200, answer.data)
        return answer.data

    def members(self, name):
        answer = self.call(name, api_members.members, role="viewer")
        self.assertEqual(answer.code, 200, answer.data)
        return answer.data

    def rows(self, name, query, *values):
        with store.transaction(self.sites[name].room.id) as tx:
            return [dict(row) for row in tx.execute(query, values)]

    def outbox(self, name):
        return self.rows(name, "SELECT epoch, n, type, seq, state, why FROM exchange_outbox ORDER BY epoch, n")

    def messages(self, name):
        return self.rows(name, "SELECT seq, sender_id, standing, body FROM messages WHERE kind = 'message'"
                               " ORDER BY seq")

    def asks(self, name):
        """The triggers that the other site's operator opened here."""
        return self.rows(name, "SELECT member_id, trigger_seq, state FROM reply_triggers WHERE source = ?"
                               " ORDER BY rowid", records.TRIGGER_SOURCE)

    def say(self, name, text):
        """One message of the operator of this site, through the order of the room."""
        site = self.sites[name]
        ctx = PostContext(site.room.id, Principal(site.account, "operator"), secrets.token_hex(16), text,
                          device_owner=site.account)
        self.said[text] = pipeline.operator_post(pipeline.real_gates(), ctx).seq

    # --- The carrier ---

    @contextlib.contextmanager
    def line(self, name):
        """One connection to the carrier socket of a site: the answer of `need`, and the function that asks. The
        socket has one place, and the server gives it back a moment after the caller before closed."""
        path = self.sites[name].room.exchange.carrier_socket
        for _ in range(250):
            channel = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            channel.settimeout(10)
            channel.connect(path)
            reader = channel.makefile("rb")

            def ask(channel=channel, reader=reader, **request):
                channel.sendall(json.dumps(request).encode("ascii") + b"\n")
                return json.loads(reader.readline())

            try:
                need = ask(type="need")
            except (OSError, ValueError):
                need = {"error": "busy"}
            if need != {"error": "busy"}:
                break
            reader.close()
            channel.close()
            time.sleep(0.02)
        else:
            self.fail("The carrier socket stayed busy")
        try:
            yield need, ask
        finally:
            reader.close()
            channel.close()

    def carrier_pass(self, name):
        """One pass of the carrier of a site, in the order of section 8.2. True when an envelope moved."""
        told = self.told[name] = {"need": None, "tip": None, "in": [], "out": None}
        moved = False
        with self.line(name) as (need, ask):
            told["need"] = need
            if "error" in need:
                return False
            base = dict(api=records.API_VERSION, pair=need["pair"])
            fetched = self.pushed[PARTNER[name]].get(need["pair"], {})
            if fetched:
                told["tip"] = ask(type="tip", **base, **fetched[max(fetched)])
                wanted = {stream["epoch"]: stream["need"] for stream in need["streams"]}
                for place in sorted(fetched):
                    if place[1] < wanted.get(place[0], 1):
                        continue
                    verdict = ask(type="in", **base, **fetched[place])["verdict"]
                    told["in"].append(verdict)
                    if verdict not in records.VERDICTS_SETTLING:
                        break
                    moved = True
            after, mine = need["out_after"], self.pushed[name].setdefault(need["pair"], {})
            while True:
                answer = told["out"] = ask(type="out", **base, after=after, limit=records.OUT_LIMIT)
                if "error" in answer or not answer["files"]:
                    break
                for entry in answer["files"]:
                    mine[entry["epoch"], entry["n"]] = dict(origin=need["site"], **entry)
                after = {field: answer["files"][-1][field] for field in records.POSITION_FIELDS}
                self.assertEqual(ask(type="published", **base, through=after, rewrite=need["rewrite"]), {"ok": True})
                moved = True
                if not answer["more"]:
                    break
            report = dict(at=int(store.CLOCK()), result="ok", detail=None)
            self.assertEqual(ask(type="status", **base, fetch=report, push=report, rewrite_supported=True),
                             {"ok": True})
        return moved

    def settle(self):
        """Carry the envelopes from socket to socket until a round moves none. The clock goes on first, so that a
        receipt is due."""
        self.ahead += records.RECEIPT_EVERY_SECONDS + 1
        for _ in range(12):
            moved = [self.carrier_pass(name) for name in SITES]
            if not any(moved):
                return
        self.fail("The two sites did not come to rest")

    # --- What a site shows ---

    def shown(self, name):
        record = self.terminal(name).peek()
        if record is None:
            return None
        types = [row["type"] for row in self.outbox(name)]
        numbered, self.counted[name] = types[self.counted[name]:], len(types)
        data = self.page(name)
        pending = data["pending_confirm"]
        return Shown((record["state"], record["epoch"], record["partner"] is not None),
                     tuple((stream["epoch"], stream["state"]) for stream in self.told[name]["need"]["streams"]),
                     tuple(sorted(numbered)),
                     (data["exchange"]["state"], data["exchange"]["link"], pending and pending["kind"]))

    def assert_drained(self, step):
        """While both sites are paired and none is cut, each one waits for the number after the last one that the
        other site numbered in the epoch of now."""
        found = {name: self.terminal(name).peek() for name in SITES}
        if any(row is None or row["partner"] is None or row["state"] == "cut" for row in found.values()):
            return
        for name, row in found.items():
            need = next(stream["need"] for stream in self.told[name]["need"]["streams"]
                        if stream["epoch"] == row["epoch"])
            sent = sum(1 for envelope in self.outbox(PARTNER[name]) if envelope["epoch"] == row["epoch"])
            self.assertEqual(need, sent + 1, step)

    # --- The steps, and what each one adds to its row ---

    def unpaired(self):
        self.assertEqual({name: self.told[name]["need"] for name in SITES},
                         dict.fromkeys(SITES, {"error": "unavailable"}))

    def invite(self):
        self.invitation = self.terminal("north").invite()

    def accept(self):
        self.terminal("south").accept(self.invitation)

    def same_digits(self):
        """Both owners read the same digits for the same confirmation."""
        north, south = (self.page(name)["pending_confirm"] for name in SITES)
        self.assertEqual([north[field] for field in ("digits", "pair", "epoch", "kind")],
                         [south[field] for field in ("digits", "pair", "epoch", "kind")])
        return north

    def confirm(self, name):
        pending = self.page(name)["pending_confirm"]
        answer = self.call(name, api_members.confirm, pair=pending["pair"], revision=pending["revision"])
        self.assertEqual((answer.code, answer.data), (200, {"state": "confirmed"}))

    def restart(self):
        self.before = {name: self.outbox(name) for name in SITES}
        self.servers.close()
        for site in self.sites.values():
            self.assertIsNone(api.running(site.room.id))
            self.assertFalse(Path(site.room.exchange.carrier_socket).exists())
        self.start()

    def restarted(self):
        self.assertEqual({name: self.outbox(name) for name in SITES}, self.before)

    def let_ask(self):
        """North lets its agent be asked. No owner does anything for a member of the other site."""
        answer = self.call("north", api_members.asks, member_id=self.sites["north"].agent, on=True,
                           revision=self.page("north")["revision"])
        self.assertEqual(answer.code, 200, answer.data)

    def admitted(self):
        for name in SITES:
            # The agent and the operator of each site, each admitted by the other one.
            data = self.members(name)
            self.assertEqual([[row["active"] for row in data[where]] for where in records.MEMBER_SITES],
                             [[True, True], [True, True]], name)
            with store.transaction(self.sites[name].room.id) as tx:
                agents, persons = Roster.describe(tx), ExchangeRoster.persons(tx)
            north, south = ("local", "outside") if name == "north" else ("outside", "local")
            self.assertCountEqual([(row["handle"], row["site"]) for row in agents],
                                  [("review", north), ("notes", south)])
            self.assertCountEqual([(row["handle"], row["site"], row["role"]) for row in persons],
                                  [("moss", north, "operator"), ("kite", south, "operator")])

    def asks_on(self):
        self.admitted()
        for name in SITES:
            self.assertEqual([row["member_id"] for row in self.members(name)["local"] if row["asks"]],
                             [self.sites["north"].agent] if name == "north" else [])

    def crossed(self, sender, text):
        """The message is taken at the other site as information of an outside member, and the page of its writer
        says so."""
        receiver = PARTNER[sender]
        outbound = self.page(sender)["exchange"]["outbound"]
        self.assertEqual(outbound[str(self.said[text])], {"state": "taken"})
        copy = self.messages(receiver)[-1]
        self.assertEqual((copy["body"], copy["standing"], copy["sender_id"].startswith(records.OUTSIDE_PREFIX)),
                         (text, None, True))
        self.assertEqual(self.page(receiver)["exchange"]["external"][str(copy["seq"])]["sender_site"], sender)

    def asked(self):
        self.crossed("south", ASK)
        opened = self.asks("north")
        self.assertEqual([(row["member_id"], row["trigger_seq"], row["state"]) for row in opened],
                         [(self.sites["north"].agent, self.messages("north")[-1]["seq"], "open")])
        with store.transaction(self.sites["north"].room.id) as tx:
            numbers = api_settings.read(tx)[0]
        self.assertEqual((numbers["asks_per_member_hour"], numbers["asks_room_hour"]), (4, 12))

    def change_keys(self):
        self.terminal("south").accept(self.terminal("north").rekey())
        pending = self.same_digits()
        self.assertEqual((pending["kind"], pending["epoch"]), ("rekey", 2))
        for name in SITES:
            self.confirm(name)

    def changed(self):
        for name in SITES:
            pairing = self.terminal(name)
            record = pairing.record()
            self.assertEqual(("next" in record, record["closed"], pairing.intent_record()), (False, [], None), name)

    def over_the_limit(self):
        """North takes one message an hour of an outside member, and the operator of South wrote two in this one."""
        settings = self.call("north", api_settings.read_route)
        self.assertEqual(settings.code, 200, settings.data)
        answer = self.call("north", api_settings.write_route, change={"member_per_hour": 1},
                           revision=settings.data["revision"])
        self.assertEqual(answer.code, 200, answer.data)
        self.before = self.messages("north")
        self.say("south", OVER)

    def not_taken(self):
        self.assertEqual(self.messages("north"), self.before)
        self.assertEqual(self.page("north")["exchange"]["not_taken_here"].get("rate"), 1)
        self.assertEqual(self.page("south")["exchange"]["outbound"][str(self.said[OVER])],
                         {"state": "not_taken", "why": "rate"})

    def cut(self):
        self.before = [message["body"] for message in self.messages("north")]
        answer = self.call("north", api.cut, revision=self.page("north")["revision"])
        self.assertEqual((answer.code, answer.data), (200, {"state": "cut"}))
        # At once: the ask is ended when the cut returns, before any carrier pass.
        self.assertEqual([row["state"] for row in self.asks("north")], ["cancelled"])
        # South hears no word of the cut and writes on. North writes for itself.
        self.say("south", LATE)
        self.say("north", LOCAL)

    def cut_off(self):
        told = self.told["north"]
        self.assertEqual((told["need"]["state"], told["tip"], told["in"], told["out"]),
                         ("cut", {"ok": False, "verdict": "cut"}, ["cut"], {"error": "unavailable"}))
        self.assertEqual([message["body"] for message in self.messages("north")], [*self.before, LOCAL])
        self.assertEqual(self.page("south")["exchange"]["outbound"][str(self.said[LATE])], {"state": "published"})

    def purge(self):
        self.before = self.messages("north")
        outside = [message for message in self.before if message["sender_id"].startswith(records.OUTSIDE_PREFIX)]
        self.assertEqual([message["body"] for message in outside], [ASK, ANSWER])
        for removed in (len(outside), 0):
            answer = self.call("north", api.purge, revision=self.page("north")["revision"])
            self.assertEqual((answer.code, answer.data), (200, {"removed": removed}))

    def purged(self):
        outside = [message["seq"] for message in self.before
                   if message["sender_id"].startswith(records.OUTSIDE_PREFIX)]
        # The room stays readable: the same rows, and only the copies of the other site lost their text.
        self.assertEqual(self.messages("north"), [
            {**message, "body": retention.REMOVED} if message["seq"] in outside else message
            for message in self.before])
        self.assertEqual(sorted(self.page("north")["exchange"]["removed"]), outside)

    # --- The table ---

    def test_two_sites_pair_talk_ask_change_keys_and_cut(self):
        def both(*args, **more):
            return (shown_as(*args, **more),) * 2

        table = (
            # The step, what is done, what the row adds, and what North and South show after it.
            ("start", self.start, self.unpaired, None, None),
            ("invite", self.invite, None, shown_as("invited", "pending", ["hello"], pinned=False), None),
            ("accept", self.accept, self.same_digits,
             shown_as("invited", "pending", pending="pair"), shown_as("accepted", "pending", ["hello"], "pair")),
            ("Confirm at North", partial(self.confirm, "north"), None,
             shown_as("confirmed", "current", ["hello"]), shown_as("accepted", "pending", pending="pair")),
            ("Confirm at South", partial(self.confirm, "south"), self.admitted,
             shown_as("confirmed", "current", ["roster"]),
             shown_as("confirmed", "current", ["hello", "roster", "roster", "roster"])),
            ("restart before the first message", self.restart, self.restarted, *both("confirmed", "current")),
            ("North lets its agent be asked", self.let_ask, self.asks_on, *both("confirmed", "current")),
            ("an ask of South's operator after seeing the roster", partial(self.say, "south", ASK), self.asked,
             shown_as("confirmed", "current", ["receipt"]), shown_as("confirmed", "current", ["message"])),
            ("a message of North", partial(self.say, "north", PLAN), partial(self.crossed, "north", PLAN),
             shown_as("confirmed", "current", ["message"]), shown_as("confirmed", "current", ["receipt"])),
            ("a message of South", partial(self.say, "south", ANSWER), partial(self.crossed, "south", ANSWER),
             shown_as("confirmed", "current", ["receipt"]), shown_as("confirmed", "current", ["message"])),
            ("a key change", self.change_keys, self.changed, *both("confirmed", "current", ["hello"], epoch=2)),
            ("a message over the limit", self.over_the_limit, self.not_taken,
             shown_as("confirmed", "current", ["receipt", "roster"], epoch=2),
             shown_as("confirmed", "current", ["message"], epoch=2)),
            ("North cuts", self.cut, self.cut_off,
             shown_as("cut", "cut", epoch=2), shown_as("confirmed", "current", ["message"], epoch=2)),
            ("purge-external after the cut", self.purge, self.purged,
             shown_as("cut", "cut", epoch=2), shown_as("confirmed", "current", epoch=2)),
        )
        for step, act, then, north, south in table:
            act()
            self.settle()
            self.assertEqual({name: self.shown(name) for name in SITES}, {"north": north, "south": south}, step)
            self.assert_drained(step)
            if then is not None:
                then()


if __name__ == "__main__":
    unittest.main()
