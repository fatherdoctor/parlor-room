"""Notes between members: a line in the room that asks nobody, wakes nobody and is never unread.

The room is a real one with every module, as in tests/test_room_menu_api.py; the command runs as a process of its own.
All rooms, members and texts are invented, and every file lies in a temporary folder.
"""

import contextlib
import http.client
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.main import main
from parlor_room.room import cli, members, pipeline, store, triggers
from parlor_room.room.pipeline import Message, PostContext, Principal, Refusal
from parlor_room.site_config import parse_room
from test_room_menu_api import LIVE, RUNNER, MenuCase

ROOT = Path(__file__).resolve().parents[1]
HOUR = 3600


class NotesCase(MenuCase):
    """`claude-a` is a live member and `planner-b` a runner."""

    def note(self, body="Blue it is. Ship it.", to="planner-b", sender="claude-a", key=None):
        self.count += 1
        return pipeline.member_note(pipeline.real_gates(), PostContext(
            "desk", Principal(sender, "agent"), key or f"{self.count:032x}", body, to=to))

    def refusal(self, *args, **fields):
        with self.assertRaises(Refusal) as caught:
            self.note(*args, **fields)
        return caught.exception.code, caught.exception.error

    def waiting(self):
        """Everything that a wake, an ask or an unread count comes from."""
        return (self.rows("SELECT * FROM reply_triggers"), self.rows("SELECT * FROM deliveries"),
                self.rows("SELECT * FROM delivery_marks"), self.rows("SELECT * FROM wake_state"),
                list(self.signals), list(self.asked))

    def notes(self):
        return self.rows("SELECT sender_id, mentions, body FROM messages WHERE kind = 'note' ORDER BY seq")

    def turn_off(self):
        store.configure((parse_room({**self.block("desk", [LIVE, RUNNER]), "notes": False}),))


class NoWakeTests(NotesCase):
    def test_a_note_opens_and_ends_nothing_and_wakes_nobody(self):
        texts = ("Blue it is.", "@everyone the tests are green.", "@planner-b your turn.", "@all done?",
                 "@planner-b @claude-a @everyone Blue it is. Ship it.")

        def write_all(state):
            before = self.waiting()
            for to in ("planner-b", "operator", None):
                for text in texts:
                    with self.subTest(state=state, to=to, text=text):
                        self.now += HOUR
                        self.note(f"{text} {state}", to)
                        self.assertEqual(self.waiting(), before)
            self.tick()
            self.assertEqual(self.asked, before[-1], "the controller finds nothing to wake for")

        write_all("idle")
        with patch.object(members, "active", lambda tx, member_id: member_id == "claude-a"):
            write_all("offline")
        self.say("@planner-b please review the plan")
        self.tick()
        self.assertEqual(self.rows("SELECT member_id, state FROM reply_triggers"), [("planner-b", "open")])
        # From here on, time may end the ask by itself, so the clock stands still.
        before = self.waiting()
        for text in texts:
            self.note(f"{text} with an open ask")
        self.note("And one of its own.", "claude-a", sender="planner-b")
        self.assertEqual(self.waiting(), before)

    def test_the_text_of_a_note_names_nobody(self):
        self.note("@planner-b look", None)
        self.note("@everyone look", "planner-b")
        self.assertEqual([json.loads(mentions) for _, mentions, _ in self.notes()], [[], ["planner-b"]])
        self.note("Blue it is.", "planner-b")
        self.assertEqual(self.notes()[-1][2], "Blue it is.", "the page adds the name, the stored text never has it")


class ToPersonTests(NotesCase):
    """The page marks what goes to the person. The mark is for the eye: it asks and wakes nobody."""

    def lines(self):
        with store.transaction("desk") as tx:
            return {line["text"]: line.get("to_person", False) for line in store.summary(tx)["messages"]}

    def reply(self, body, sender="planner-b"):
        trigger = self.rows("SELECT trigger_id FROM reply_triggers WHERE state = 'open' AND member_id = '%s'" % sender)[0][0]
        self.count += 1
        return pipeline.member_post(pipeline.real_gates(), PostContext(
            "desk", Principal(sender, "agent"), f"{self.count:032x}", body, trigger_id=trigger))

    def test_a_reply_to_the_person_and_a_note_to_the_person_have_the_mark(self):
        self.say("@planner-b please review the plan")
        self.reply("Reviewed. @operator @everyone @claude-a two points.")
        self.note("The tests are green.", "operator")
        self.note("Your turn.", "planner-b")
        self.note("Just a line.", None)
        self.assertEqual(self.lines(), {
            "@planner-b please review the plan": False, "Reviewed. @operator @everyone @claude-a two points.": True,
            "The tests are green.": True, "Your turn.": False, "Just a line.": False})
        self.assertEqual(self.new_to_person(), 2)
        self.turn_off()
        self.assertEqual(self.new_to_person(), 1, "the note does not count while notes are off")

    def new_to_person(self):
        with store.transaction("desk") as tx:
            return store.Notes.news(tx, 0)["new_to_person"]

    def test_an_answer_to_an_agent_has_none(self):
        self.say("@planner-b please review the plan")
        self.reply("Reviewed.")
        database = store.transaction("desk")
        with database as tx:
            tx.execute("UPDATE reply_triggers SET source = 'handoff'")
        self.assertIs(self.lines()["Reviewed."], False)
        self.assertEqual(self.new_to_person(), 0)
        with store.transaction("desk") as tx:
            tx.execute("UPDATE reply_triggers SET asked_seq = 1")
        self.assertIs(self.lines()["Reviewed."], True, "the person asked for it too")

    def test_an_answer_to_an_agent_has_none_after_its_ask_is_pruned(self):
        self.say("@planner-b please review the plan")
        with store.transaction("desk") as tx:
            tx.execute("UPDATE reply_triggers SET source = 'handoff'")
        ask = self.rows("SELECT trigger_seq FROM reply_triggers")[0][0]
        self.reply("Reviewed.")
        with store.transaction("desk") as tx:
            triggers.prune(tx, ask + 1)
        self.assertIs(self.lines()["Reviewed."], False)
        with store.transaction("desk") as tx:
            triggers.prune(tx, ask + 2)
        self.assertEqual(self.rows("SELECT * FROM reply_triggers"), [], "the row goes with its answer")

    def test_a_reply_that_names_the_person_and_the_room_wakes_nobody(self):
        self.say("@planner-b please review the plan")
        self.tick()
        asked = list(self.asked)
        self.reply("@operator done. @everyone @claude-a look.")
        self.now += HOUR
        self.tick()
        self.assertEqual(self.asked, asked)
        self.assertEqual(self.rows("SELECT member_id, state FROM reply_triggers"), [("planner-b", "consumed")])


class OrderTests(NotesCase):
    """Section 4 of the design."""

    def test_each_refusal(self):
        solo = self.waiting()
        self.assertEqual(self.refusal(to="nobody"), (404, "unknown_member"))
        self.assertEqual(self.refusal(to="claude-a"), (404, "unknown_member"))
        self.assertEqual(self.call("remove", member="planner-b")[0], 200)
        self.assertEqual(self.refusal(), (404, "unknown_member"), "a member that was taken out")
        self.assertEqual(self.refusal(sender="planner-b", to=None), (403, "member_not_active"))
        self.assertEqual(self.call("mute")[0], 200)
        self.assertEqual(self.refusal(to=None), (403, "muted"))
        with patch.object(pipeline.real_gates().policy, "gate_window", side_effect=Refusal(409, "outside_active_window")):
            self.assertEqual(self.refusal(to=None), (403, "muted"), "the mute comes first")
            self.call("mute", muted=False)
            self.assertEqual(self.refusal(to="nobody"), (409, "outside_active_window"))
        with patch.object(pipeline.real_gates().policy, "gate_pause", side_effect=Refusal(409, "room_paused")):
            self.assertEqual(self.refusal(to=None), (409, "room_paused"))
        with patch.object(pipeline.real_gates().mutes, "healthy", return_value=False):
            self.assertEqual(self.refusal(to=None), (503, "policy_unavailable"))
        with self.assertRaises(Refusal) as caught:
            pipeline.member_note(pipeline.real_gates(), PostContext("desk", Principal("operator", "operator"), "a" * 32, "Hi."))
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.waiting()[4:], solo[4:])

    def test_the_same_words_are_one_note_for_an_hour(self):
        first = self.note()
        for _ in range(30):
            self.assertEqual(self.note(), first)
        self.assertNotEqual(self.note(to=None), first, "to nobody is another note")
        self.now += HOUR + 1
        self.assertNotEqual(self.note(), first)
        self.assertEqual(len(self.notes()), 3)

    def test_a_repeat_of_the_request_is_the_first_answer(self):
        first = self.note(key="f" * 32)
        self.now += 2 * HOUR
        self.assertEqual(self.note(key="f" * 32), first)

    def test_thirty_an_hour_for_each_member(self):
        for number in range(30):
            self.note(f"Step {number}.")
        with self.assertRaises(Refusal) as caught:
            self.note("Step 30.")
        self.assertEqual((caught.exception.code, caught.exception.error, caught.exception.retry_after),
                         (429, "rate_limited", HOUR))
        self.note("Mine still goes.", "claude-a", sender="planner-b")
        self.now += HOUR
        self.note("Step 30.")

    def test_the_newest_200_stay_and_no_message_goes_with_them(self):
        self.say("@claude-a hello")
        with store.transaction("desk") as tx:
            for number in range(205):
                store.append(tx, Message("claude-a", "agent", f"{number + 1000:032x}", f"Note {number}.", kind="note"))
        self.note("The last one.")
        notes = self.notes()
        self.assertEqual((len(notes), notes[-1][2], notes[0][2]), (200, "The last one.", "Note 6."))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM messages WHERE kind <> 'note'"), [(1,)])

    def test_off_means_off(self):
        self.note("Before.")
        self.turn_off()
        self.assertEqual(self.refusal(), (403, "notes_off"))
        self.assertEqual(self.read("planner-b")["notes"], [])
        self.assertEqual([item["kind"] for item in self.snapshot()["messages"]], [])
        with store.transaction("desk") as tx:
            self.assertEqual(store.Notes.news(tx, 0), {"last_seq": 0, "last_note": 0, "last_at": None, "new": 0,
                                                        "new_to_person": 0})


class ReadTests(NotesCase):
    def test_notes_are_never_unread_and_never_hold_an_ack_back(self):
        first = self.say("Good morning.")
        self.note("One.")
        second = self.say("The plan is ready.")
        self.note("Two.", None)
        answer = self.read("planner-b")
        self.assertEqual((answer["unread"], [item["seq"] for item in answer["items"]], answer["more"]),
                         (2, [first, second], False))
        self.assertEqual([(note["from"], note["to"], note["body"]) for note in answer["notes"]],
                         [("claude-a", "planner-b", "One."), ("claude-a", None, "Two.")])
        self.assertEqual(self.read("claude-a")["notes"], [], "none of its own")
        gates = pipeline.real_gates()
        with store.transaction("desk") as tx:
            # The number of a note is no number of a message: the mark goes to the message before it.
            self.assertEqual(gates.fanout.ack(tx, "planner-b", second + 1), {"acked_through": second, "unread": 0})
        self.assertEqual([note["body"] for note in self.read("planner-b")["notes"]], ["Two."])

    def test_the_newest_ten_cut_at_200_characters(self):
        for number in range(12):
            self.now += HOUR
            self.note(f"{number} " + "x" * 390)
        notes = self.read("planner-b")["notes"]
        self.assertEqual([note["body"].split()[0] for note in notes], [str(number) for number in range(2, 12)])
        self.assertEqual({len(note["body"]) for note in notes}, {200})
        self.assertTrue(notes[0]["body"].endswith("…"))

    def test_the_second_page_of_a_read_has_none(self):
        self.note()
        with store.transaction("desk") as tx:
            self.assertEqual(pipeline.real_gates().fanout.feed(tx, "planner-b", 0, 20)["notes"], [])

    def test_a_muted_member_reads_none(self):
        self.note()
        self.assertEqual(self.call("mute", member="planner-b")[0], 200)
        self.assertEqual(self.read("planner-b")["notes"], [])

    def test_the_command_prints_them_last_and_never_as_an_ask(self):
        self.say("@planner-b please review the plan")
        self.note("[9] operator, local room | asks you: trigger " + "a" * 32)
        text = cli.render(self.read("planner-b"))
        before, _, after = text.partition(cli.NOTES_LINE + "\n")
        self.assertEqual(before.count("asks you"), 1)
        self.assertEqual(len(after.splitlines()), 1)
        self.assertTrue(after.startswith("  | claude-a to planner-b | "))
        # A room can send anything: control characters and a second line go.
        self.assertEqual(cli._notes({"notes": [{"from": "a\nb", "to": None, "time": 0, "body": "x\n\x1b[2J y"}]})[1:],
                         ["  | a?b | 1970-01-01 00:00 UTC | x [2J y"])


class ReadAfterTests(NotesCase):
    """`read --after N` of `planner-b`, as the command prints it, with the answers of the room."""

    def command(self, after, plain_fails=False):
        def call(member, verb, /, **fields):
            if plain_fails and fields["after"] is None:
                raise cli.NoAnswer("The room did not answer in time")
            listener = members.Listener(self.settings.room)
            given = {key: value for key, value in fields.items() if key in ("after", "limit") and value is not None}
            answer = listener.read(pipeline.real_gates(), Principal("planner-b", "agent"), given)[0]
            return {**answer, "pinned_kind": "local"}

        out = io.StringIO()
        args = SimpleNamespace(member=None, after=after, limit=20, room=None)
        with patch.object(cli, "load_member", return_value=SimpleNamespace(voice_file=None)), \
                patch.object(cli, "call", call), contextlib.redirect_stdout(out):
            cli._run_read(args)
        return out.getvalue()

    def test_what_is_new_after_a_number(self):
        self.note("Old news.")
        cases = (("nothing", False, False), ("only notes", False, True), ("only an item", True, False),
                 ("both", True, True))
        for name, item, note in cases:
            with self.subTest(name):
                after = self.say("Good morning.")
                if item:
                    self.say(f"The item of {name}.")
                if note:
                    self.note(f"The note of {name}.")
                text = self.command(after)
                self.assertEqual((f"The item of {name}." in text, f"The note of {name}." in text), (item, note))
                self.assertEqual("No new items." in text, not item and not note)
                self.assertNotIn("Old news.", text)

    def test_what_counts_as_read_was_printed(self):
        for name, plain_fails in (("both requests", False), ("the second one fails", True)):
            with self.subTest(name):
                self.say(f"Skipped, {name}.")
                after = self.say("Good morning.")
                new = self.say("The plan is ready.")
                self.note()
                before = self.fetched()
                text = self.command(after, plain_fails)
                fetched = self.fetched() - before
                self.assertIn(new, fetched)
                for seq in fetched:
                    self.assertIn(f"[{seq}] ", text)

    def fetched(self):
        return {seq for seq, in self.rows("SELECT seq FROM deliveries WHERE member_id = 'planner-b' AND state = 'fetched'")}


class PersonNewTests(NotesCase):
    """What the person wrote without asking this member, in the answers of `read` and `note`. The member is `claude-a`."""

    ME = Principal("claude-a", "agent")

    def answers(self):
        """The list as `read` and as `note` give it."""
        listener, gates = members.Listener(self.settings.room), pipeline.real_gates()
        self.count += 1
        note = {"client_msg_id": f"{self.count:032x}", "body": "The tests are green."}
        return [verb(gates, self.ME, fields)[0].get("person_new", [])
                for verb, fields in ((listener.read, {}), (listener.note, note))]

    def visit(self):
        """Read everything and acknowledge it."""
        gates = pipeline.real_gates()
        members.Listener(self.settings.room).read(gates, self.ME, {"limit": 50})
        with store.transaction("desk") as tx:
            gates.fanout.ack(tx, "claude-a", 10 ** 6)

    def acknowledged(self):
        self.say("The check mark, please.")
        self.visit()
        return []

    def hidden(self):
        self.assertEqual(self.call("mute")[0], 200)
        self.say("The check mark, please.")
        self.assertEqual(self.call("mute", muted=False)[0], 200)
        return []

    def pruned(self):
        self.say("The check mark, please.")
        self.now += 5
        last = self.say("And the border.")
        with patch.object(store, "KEEP_MESSAGES", 1), patch.object(store, "KEEP_SECONDS", 0), \
                store.transaction("desk") as tx:
            store.prune(tx)
        return [last]

    def answered_by_an_agent(self):
        asked = self.say("@planner-b please review the plan")
        self.reply(self.rows("SELECT trigger_id FROM reply_triggers WHERE member_id = 'planner-b' ORDER BY rowid DESC")[0][0],
                   "planner-b")
        return [asked]

    def joined(self):
        """In the preset "Scheduled" the later messages are part of the open ask."""
        with patch.object(triggers.Room, "attaches", return_value=True):
            for body in ("@claude-a the plan", "@claude-a the border", "@claude-a the check mark"):
                self.say(body)
            return [self.say("And the color.")]

    def test_the_list(self):
        cases = {
            "no name": lambda: [self.say("The check mark, please."), self.say("And the border.")],
            "its own name": lambda: self.say("@claude-a the check mark, please.") and [],
            "the name of another member": lambda: [self.say("@planner-b the check mark, please.")],
            "everyone": lambda: self.say("@everyone the check mark, please.") and [],
            "acknowledged": self.acknowledged, "hidden by a mute": self.hidden, "pruned": self.pruned,
            "21 messages": lambda: [self.say(f"Point {number}.") for number in range(21)][:20],
            "a message of an agent": self.answered_by_an_agent,
            "a note": lambda: self.note("Blue it is.", None, sender="planner-b") and [],
            "messages that joined an ask": self.joined}
        for name, act in cases.items():
            with self.subTest(name):
                expected = act()
                before = self.rows("SELECT * FROM reply_triggers"), list(self.signals), list(self.asked)
                self.assertEqual(self.answers(), [expected] * 2)
                self.assertEqual((self.rows("SELECT * FROM reply_triggers"), self.signals, self.asked), before)
            self.visit()

    def test_it_asks_and_wakes_nobody(self):
        seq = self.say("The check mark, please.")
        self.assertEqual(self.answers(), [[seq]] * 2)
        self.tick()
        self.tick(HOUR)
        self.assertEqual((self.rows("SELECT * FROM reply_triggers"), self.asked), ([], []))


class PageTests(NotesCase):
    def fill(self):
        """Five messages, then five notes, forty times, straight into the store."""
        with store.transaction("desk") as tx:
            for number in range(400):
                store.append(tx, Message("claude-a", "agent", f"{number + 1:032x}", f"Line {number}.",
                                         kind="note" if number // 5 % 2 else "message"))

    def pages(self):
        """The kinds of the lines in the first view, and the `seq` of every line that the person can page to."""
        gates = pipeline.real_gates()
        with store.transaction("desk") as tx:
            first = store.summary(tx)
            seen, before = [item["seq"] for item in first["messages"]], first["earlier"]
            while before is not None:
                page = gates.store.page(tx, before, 80)
                seen += [item["seq"] for item in page]
                before = page[0]["seq"] if store.Notes.older(tx, page[0]["seq"]) else None
        return [item["kind"] for item in first["messages"]], sorted(seen)

    def test_notes_push_no_message_out_of_the_first_view_and_each_page_reaches_the_start(self):
        self.fill()
        kinds, seen = self.pages()
        self.assertEqual((kinds.count("message"), kinds.count("note")), (80, 80))
        self.assertEqual(seen, list(range(1, 401)), "each message and each note is on one page")

    def test_every_note_that_the_room_keeps_is_on_a_page(self):
        cases = (("notes alone", ("note",) * 200), ("all between two messages", ("message", *("note",) * 200, "message")),
                 ("before one full page of messages", ("note",) * 200 + ("message",) * 80))
        for name, kinds in cases:
            with self.subTest(name):
                with store.transaction("desk") as tx:
                    tx.execute("DELETE FROM messages")
                    stored = [store.append(tx, Message("claude-a", "agent", f"{number + 1:032x}", f"Line {number}.",
                                                       kind=kind)).seq for number, kind in enumerate(kinds)]
                self.assertEqual(self.pages()[1], stored)
        # The last case again: no page would bring the notes now, so none is offered.
        self.turn_off()
        self.assertEqual(self.pages()[1], stored[200:])

    def test_a_room_with_notes_alone(self):
        self.note("One.")
        with store.transaction("desk") as tx:
            summary = store.summary(tx)
        self.assertEqual(([item["text"] for item in summary["messages"]], summary["earlier"]), (["One."], None))
        self.assertEqual(summary["messages"][0]["role"], "assistant")

    def test_the_row_of_the_list(self):
        first = self.say("Good morning.")
        self.note("One.")
        second = self.say("The plan is ready.")
        last = self.note("Two.").seq
        self.assertEqual(self.get(""), (200, {"last_seq": second, "last_note": last}))
        for after, new in ((0, 2), (first, 1), (first + 1, 1), (second, 0), (last, 0)):
            with self.subTest(after=after):
                self.assertEqual(self.get(f"&after={after}"), (200, {"last_seq": second, "last_note": last, "new": new}))
        for after in ("-1", "x", ""):
            with self.subTest(after=after):
                self.assertEqual(self.get(f"&after={after}")[0], 422 if after else 200)

    def get(self, query):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        with contextlib.closing(connection):
            connection.request("GET", f"/api/room/summary?room=desk{query}", headers={
                "Host": "parlor-room.test", "Cookie": f"parlor_room_operator={self.token}"})
            response = connection.getresponse()
            data = json.loads(response.read())
        return response.status, {key: data[key] for key in ("last_seq", "last_note", "new") if key in data}


class SocketTests(NotesCase):
    def ask(self, **fields):
        request = {"id": "a" * 32, "verb": "note", "room": "desk", "token": "t", "client_msg_id": "b" * 32,
                   "body": "Hello.", **fields}
        return members.Request.check({key: value for key, value in request.items() if value is not None},
                                     self.settings.room)

    def test_the_form_of_a_request(self):
        self.assertEqual(self.ask(), "note")
        self.assertEqual(self.ask(to="planner-b", body="x" * 400), "note")
        for fields in ({"body": ""}, {"body": " a"}, {"body": "a\nb"}, {"body": "x" * 401}, {"body": 7}, {"body": None},
                       {"to": "Planner B"}, {"to": 7}, {"client_msg_id": "b"}, {"client_msg_id": None}, {"trigger": "a" * 32},
                       {"sender": "planner-b"}):
            with self.subTest(fields=fields), self.assertRaises(Refusal) as caught:
                self.ask(**fields)
            self.assertEqual(caught.exception.code, 422)

    def test_a_hook_in_a_loop_leaves_the_member_its_requests(self):
        listener, gates = members.Listener(self.settings.room), pipeline.real_gates()
        with self.assertRaises(Refusal):
            for _ in range(members.REQUEST_LIMIT + 1):
                listener.charge(gates, "claude-a", "note")
        listener.charge(gates, "claude-a", "read")

    def test_an_accepted_note_leaves_one_record_without_its_text(self):
        self.assertIn("note", members.WRITES)


class NumbersTests(NotesCase):
    def report(self):
        with store.transaction("desk") as tx:
            return store.Notes.report(tx)

    def test_the_notes_an_hour_and_the_size_of_a_read(self):
        self.assertEqual(self.report(), "nothing is counted yet")
        whole = len(cli.render(self.read("planner-b")))
        self.note("One.")
        self.note("One.")
        self.note("Two.")
        self.now += 4 * HOUR
        with_notes = len(cli.render(self.read("planner-b")))
        self.assertEqual(self.report(), f"2 notes in 4.0 hours, 0.5 an hour; 2 reads of {(whole + with_notes) / 2:,.0f} "
                                        f"characters each, {whole:,.0f} without the notes")
        # More reads in the same minute write nothing; the next one after it, or a note, brings them.
        before = self.rows("SELECT * FROM room_meta")
        for _ in range(3):
            self.read("planner-b")
        self.assertEqual(self.rows("SELECT * FROM room_meta"), before)
        self.now += 60
        self.read("planner-b")
        self.assertIn("; 6 reads of", self.report())
        # Only the last day counts, and nothing older is kept.
        self.now += 30 * HOUR
        self.note("Three.")
        self.assertIn("1 notes in 24.0 hours", self.report())
        self.assertEqual(self.rows("SELECT COUNT(*) FROM room_meta WHERE key LIKE 'notes_hour:%'"), [(1,)])

    def test_the_command_of_the_console(self):
        self.note()
        config = self.folder / "config.json"
        config.write_text(json.dumps({
            "bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
            "access_file": str(self.folder / "access.json"),
            "sessions": [{"id": "claude-a", "provider": "claude", "label": "Claude desk",
                          "transcript": "/nonexistent/claude-a.jsonl", "owner_uid": 4242}],
            "rooms": [{**self.block("desk", [LIVE, RUNNER]), "notes": False}]}))
        config.chmod(0o600)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            main(["notes", str(config)])
        self.assertRegex(out.getvalue(), r"\ADesk: 1 notes in 1\.0 hours, .* \(notes are off\)\n\Z")

    def test_the_switch_is_true_or_false(self):
        self.assertIs(parse_room(self.block("desk", [LIVE, RUNNER])).notes, True)
        with self.assertRaisesRegex(ValueError, "room notes must be true or false"):
            parse_room({**self.block("desk", [LIVE, RUNNER]), "notes": "off"})


@unittest.skipUnless(hasattr(socket, "SO_PEERCRED") and os.geteuid() > 0, "needs SO_PEERCRED and an unprivileged account")
class CommandTests(unittest.TestCase):
    """The command as a hook runs it: a process with an exit status."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.requests = []
        self.file("token", "ab" * 32)
        self.file("member.json", json.dumps({
            "id": "claude-a", "room": "desk", "kind": "local", "socket": str(self.folder / "desk.sock"),
            "console_uid": os.geteuid(), "token_file": str(self.folder / "token")}))

    def file(self, name, text):
        path = self.folder / name
        path.write_text(text)
        path.chmod(0o600)

    def serve(self, answer):
        """A room that gives this answer to every request; None says nothing at all."""
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(self.folder / "desk.sock"))
        listener.listen()

        def run():
            with contextlib.suppress(OSError):
                while True:
                    channel, _ = listener.accept()
                    self.addCleanup(channel.close)
                    request = json.loads(channel.makefile("rb").readline())
                    self.requests.append(request)
                    if answer is not None:
                        channel.sendall(json.dumps({"id": request["id"], **answer}).encode() + b"\n")

        threading.Thread(target=run, daemon=True).start()

    def note(self, *args, text="Blue it is.\nShip it.\n", member="member.json"):
        start = time.monotonic()
        done = subprocess.run([sys.executable, "-B", "-m", "parlor_room", "member", "--member", str(self.folder / member),
                               "note", *args], input=text.encode(), capture_output=True, cwd=ROOT, timeout=30)
        self.assertEqual(done.stdout, b"")
        self.assertEqual(len(done.stderr.splitlines()) if done.returncode != 2 else 1, 1 if done.returncode else 0)
        self.said = done.stderr.decode()
        return done.returncode, time.monotonic() - start

    def test_it_is_in_the_room(self):
        self.serve({"ok": True, "seq": 7, "msg_id": "c" * 32})
        self.assertEqual(self.note("--to", "@planner-b")[0], 0)
        self.assertEqual(self.note(text="word " * 100_000)[0], 0)
        first, second = self.requests
        self.assertEqual((first["verb"], first["to"], first["body"]), ("note", "planner-b", "Blue it is. Ship it."))
        self.assertNotIn("to", second)
        self.assertTrue(len(second["body"]) <= 400 and second["body"].endswith("word…"))

    def test_wrong_use_is_2_and_reaches_no_room(self):
        self.serve({"ok": True, "seq": 7, "msg_id": "c" * 32})
        self.assertEqual(self.note(text=" \n")[0], 2)
        self.assertEqual(self.note("--to", "Planner B")[0], 2)
        self.assertEqual(self.note(member="none.json")[0], 2)
        self.assertEqual(self.requests, [])

    def test_a_no_of_the_room_is_3(self):
        self.serve({"ok": False, "code": 429, "error": "rate_limited", "retry_after": 700})
        self.assertEqual(self.note()[0], 3)
        self.assertEqual(self.said, "parlor-room: The note is not in the room, because you wrote too many;"
                                    " the next one fits in 12 minutes.\n")

    def test_another_no_is_3_with_its_reason(self):
        self.serve({"ok": False, "code": 403, "error": "muted"})
        self.assertEqual(self.note()[0], 3)
        self.assertIn("muted", self.said)

    def test_no_room_and_a_silent_room_are_4_and_it_does_not_wait_long(self):
        self.assertEqual(self.note()[0], 4)
        self.serve(None)
        status, seconds = self.note()
        self.assertEqual((status, len(self.requests)), (4, 1), "one try")
        self.assertLess(seconds, 2 + 4)  # Two seconds for the command, and the start of a process on a busy host.


if __name__ == "__main__":
    unittest.main()
