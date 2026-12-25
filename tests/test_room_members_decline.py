"""Additional member socket tests."""

import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import terminal_owner
from parlor_room.room import cli, members, store
from parlor_room.room.pipeline import Refusal
from parlor_room.site_config import Profile, RoomConfig

from room_fakes import NOW
from test_room_members import (
    ACTION_KEY, AUTH_REFUSED, CALLER_TICKS, FakeSession, MemberCase, OTHER_UID,
    OWNER_PID, OWNER_TICKS, OWNER_UID, PEER_RECORD, ProcessTable, READ, RUNNER_UID,
    SNAPSHOT, STRANGER_PID, TOKEN_A, TOKEN_B, TOKEN_C, live, refused, runner,
)


class DeclineTests(MemberCase):
    def test_decline_cancels_the_trigger_with_its_reason_and_no_other(self):
        trigger, other = self.trigger(), self.trigger(seq=413)
        answer = self.call("decline", trigger=trigger, reason="failed", outcome="uncertain", outcome_key=ACTION_KEY)
        self.assertEqual(answer, {"ok": True, "trigger": trigger, "state": "cancelled"})
        self.assertEqual(self.gates.triggers.reasons, {trigger: "failed"})
        self.assertEqual(self.gates.triggers.states, {trigger: "cancelled", other: "open"})
        self.assertEqual(dict(self.gates.log)["triggers.decline"],
                         (trigger, "claude-a", "failed", "uncertain", ACTION_KEY))
        # No message is stored, and the controller is told.
        self.assertEqual((self.messages(), self.gates.wake.considered), ([], [("desk", None)]))
        self.assertEqual(self.records(), [{"action": "member_decline", "result": "accepted", "room_id": "desk",
                                           "member_id": "claude-a", "correlation_id": trigger}])

    def test_each_reason_of_the_design_is_taken(self):
        for reason in ("declined", "failed", "timeout", "stopped"):
            with self.subTest(reason=reason):
                trigger = self.trigger()
                self.assertEqual(self.call("decline", trigger=trigger, reason=reason)["state"], "cancelled")
                self.assertEqual(self.gates.triggers.reasons[trigger], reason)

    def test_a_decline_of_the_trigger_of_another_member_is_refused(self):
        trigger = self.trigger("planner-b")
        self.assertEqual(self.call("decline", trigger=trigger, reason="declined"), refused(409, "trigger_consumed"))
        self.assertEqual((self.gates.triggers.states[trigger], self.gates.triggers.reasons), ("open", {}))
        # Its owner still declines it.
        self.as_runner()
        self.assertEqual(self.call("decline", token=TOKEN_B, trigger=trigger, reason="timeout")["state"], "cancelled")

    def test_a_decline_of_a_used_trigger_is_refused(self):
        trigger = self.trigger()
        self.gates.triggers.states[trigger] = "consumed"
        self.assertEqual(self.call("decline", trigger=trigger, reason="declined"), refused(409, "trigger_consumed"))
        self.assertEqual(self.gates.triggers.reasons, {})

    def test_a_repeated_decline_returns_the_first_answer_and_changes_nothing(self):
        trigger = self.trigger()
        first = self.call("decline", trigger=trigger, reason="declined")
        self.reset()
        for reason in ("declined", "timeout"):
            with self.subTest(reason=reason):
                self.assertEqual(self.call("decline", trigger=trigger, reason=reason), first)
        # No gate ran again: not the trigger, not the turn, not the wake controller.
        self.assertEqual(self.gates.calls, [])
        self.assertEqual((self.gates.triggers.reasons, self.gates.wake.considered),
                         ({trigger: "declined"}, [("desk", None)]))

    def test_the_first_answer_of_a_decline_is_kept_for_its_member_only(self):
        trigger = self.trigger()
        self.call("decline", trigger=trigger, reason="declined")
        self.as_runner()
        self.assertEqual(self.call("decline", token=TOKEN_B, trigger=trigger, reason="declined"),
                         refused(409, "trigger_consumed"))


class IdleTests(MemberCase):
    def setUp(self):
        super().setUp()
        self.mono = 1000.0
        self.enterContext(patch.object(members, "MONOTONIC", lambda: self.mono))

    def test_each_note_goes_to_the_wake_controller_and_counts_as_a_request(self):
        for _ in range(3):
            self.assertEqual(self.call("idle"), {"ok": True})
        self.assertEqual(self.gates.wake.nudged, [("desk", "claude-a")] * 3)
        self.assertEqual(self.charges(), [("member_req:claude-a", 3)])

    def test_idle_skips_the_ancestry_walk_and_no_other_verb_does(self):
        # The owner's wake endpoint is no child of the session.
        self.table.rows[os.getpid()] = (STRANGER_PID, CALLER_TICKS)
        self.table.rows[STRANGER_PID] = (1, 600)
        self.assertEqual(self.call("idle"), {"ok": True})
        self.assertEqual((self.gates.wake.nudged, self.table.looks), ([("desk", "claude-a")], []))
        for verb, fields in (("read", {}), ("ack", {"through": 1}), ("working", {"trigger": self.trigger()}),
                             ("Idle", {}), (["idle"], {})):
            with self.subTest(verb=verb):
                self.reset()
                self.assertEqual(self.answer_of(self.line(verb, **fields)), AUTH_REFUSED)
                self.assertEqual(self.records(), [PEER_RECORD])

    def test_idle_from_a_wrong_uid_or_with_a_wrong_token_is_refused(self):
        self.reset()
        self.assertEqual(self.answer_of(self.line("idle", token=TOKEN_C)), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        self.peer_uid = OTHER_UID
        self.reset()
        self.assertEqual(self.answer_of(self.line("idle")), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        self.assertEqual((self.gates.wake.nudged, self.gates.calls, self.charges()), ([], [], []))

    def test_idle_of_a_member_that_is_not_active_nudges_nobody(self):
        self.gates.members.active_ids = set()
        self.assertEqual(self.call("idle"), refused(403, "member_not_active"))
        self.assertEqual(self.gates.wake.nudged, [])


class ServeTests(MemberCase):
    def test_the_socket_is_for_the_group_and_goes_when_the_room_stops(self):
        self.assertEqual(stat.S_IMODE(os.stat(self.socket_path).st_mode), 0o660)
        self.assertTrue(stat.S_ISSOCK(os.stat(self.socket_path).st_mode))
        self.listener.stop()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertFalse(self.socket_path.exists())
        self.assertNotIn("desk", members.Listener.serving)

    def test_an_unknown_room_is_not_served(self):
        with self.assertRaises(Refusal) as caught:
            members.serve("attic")
        self.assertEqual((caught.exception.code, caught.exception.error), (404, "unknown_room"))

    def test_a_folder_that_another_account_can_write_is_refused(self):
        folder = self.folder / "open"
        folder.mkdir()
        folder.chmod(0o777)
        lab = RoomConfig("lab", "Lab", str(self.folder / "rooms" / "lab.sqlite3"), str(folder / "lab.sock"), ())
        store.configure((self.room, lab))
        with self.assertRaisesRegex(ValueError, "folder"):
            members.serve("lab")
        self.assertEqual(list(folder.iterdir()), [])
        self.assertNotIn("lab", members.Listener.serving)

    def test_a_path_that_is_in_use_stays_as_it_is(self):
        # A second room on the socket of the first: the bind fails, and the socket of the first is not removed.
        twin = RoomConfig("twin", "Twin", str(self.folder / "rooms" / "twin.sqlite3"), str(self.socket_path), ())
        store.configure((self.room, twin))
        with self.assertRaises(OSError):
            members.serve("twin")
        self.assertIs(self.call("read")["ok"], True)

    def test_the_member_command_talks_to_the_socket(self):
        token_file = self.folder / "desk.token"
        token_file.write_text(TOKEN_A + "\n", encoding="ascii")
        token_file.chmod(0o600)
        member = cli.Member("claude-a", "desk", "local", str(self.socket_path), os.geteuid(), str(token_file))
        answer = cli.call(member, "read", after=None, limit=20)
        self.assertEqual(answer["you"], {"id": "claude-a", "handle": "claude-a"})
        self.assertIn("asks you: trigger " + READ["triggers"][0]["trigger"], cli.render(answer))
        self.assertIs(cli.call(member, "idle")["ok"], True)
        with self.assertRaises(cli.Refused) as caught:
            cli.call(member, "decline", trigger="0" * 32, reason="declined")
        self.assertEqual((caught.exception.code, caught.exception.error), (409, "trigger_consumed"))
        # A token that the room does not know: the refusal of a caller, with no request ID.
        token_file.write_text(TOKEN_C + "\n", encoding="ascii")
        with self.assertRaises(cli.Refused) as caught:
            cli.call(member, "read", after=None, limit=20)
        self.assertEqual((caught.exception.code, caught.exception.error), (403, "member_auth_refused"))


class RosterTests(unittest.TestCase):
    """`roster`, `owner_uid`, `active` and `summary`, with no socket."""

    def setUp(self):
        self.process = {"pid": OWNER_PID, "start_ticks": OWNER_TICKS}
        self.sessions = {"claude-a": FakeSession(OWNER_UID, self.process), "codex-c": FakeSession(OTHER_UID)}
        self.table = ProcessTable()
        self.room = RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", (
            live(wake_socket="/nonexistent/wake.sock", profile=Profile("Reviewer", "teal")), runner()))
        self.tx = self.open(self.room)
        for owner, name, value in ((members.Site, "settings", SimpleNamespace(sessions=self.sessions)),
                                   (terminal_owner, "process_identity", self.table.identity)):
            stand_in = patch.object(owner, name, value)
            stand_in.start()
            self.addCleanup(stand_in.stop)

    @staticmethod
    def open(room):
        """A transaction over a database that has no table yet."""
        return SimpleNamespace(room=room, now=NOW, execute=lambda sql, params=(): SimpleNamespace(fetchall=list))

    def test_the_roster_is_the_configuration(self):
        self.assertEqual(members.roster(self.tx), self.room.members)
        self.assertIsInstance(members.roster(self.tx), tuple)
        # A record with no members, as the tests of the store use it.
        self.assertEqual(members.roster(SimpleNamespace(room=SimpleNamespace(id="desk"))), ())

    def test_the_owner_of_a_member(self):
        self.assertEqual(members.owner_uid(self.tx, "claude-a"), OWNER_UID)
        self.assertEqual(members.owner_uid(self.tx, "planner-b"), RUNNER_UID)
        self.assertIsNone(members.owner_uid(self.tx, "gemini-b"))
        # A session of the site that is no member of this room.
        self.assertIsNone(members.owner_uid(self.tx, "codex-c"))
        del self.sessions["claude-a"]
        self.assertIsNone(members.owner_uid(self.tx, "claude-a"))

    def test_a_live_member_is_active_while_its_session_is_listed_and_its_owner_process_runs(self):
        self.assertIs(members.active(self.tx, "claude-a"), True)
        self.assertEqual(self.table.looks, [OWNER_PID])
        self.table.rows[OWNER_PID] = (1, OWNER_TICKS + 1)
        self.assertIs(members.active(self.tx, "claude-a"), False)
        self.table.silent = True
        self.assertIs(members.active(self.tx, "claude-a"), False)
        # A session with no pinned process is active while it is listed.
        self.sessions["claude-a"].process = None
        self.assertIs(members.active(self.tx, "claude-a"), True)
        del self.sessions["claude-a"]
        self.assertIs(members.active(self.tx, "claude-a"), False)

    def test_a_runner_is_active_while_it_is_on_the_roster(self):
        self.table.silent = True
        with patch.object(members.Site, "settings", None):
            self.assertIs(members.active(self.tx, "planner-b"), True)
            self.assertIs(members.active(self.tx, "claude-a"), False)
        self.assertIs(members.active(self.tx, "gemini-b"), False)
        self.assertIs(members.active(self.tx, "operator"), False)
        self.assertIs(members.active(SimpleNamespace(room=SimpleNamespace(id="desk")), "planner-b"), False)

    def test_the_summary_has_the_shape_of_the_members_key_of_the_fixture(self):
        # `muted` is a state of another module, and nobody works here: this module gives false for both.
        # `profile` always has its three keys here.
        expected = [{**row, "muted": False, "running": False,
                     "profile": {"name": None, "look": None, "face": None, **(row["profile"] or {})}}
                    for row in SNAPSHOT["members"]]
        self.assertEqual(members.summary(self.tx), expected)
        self.assertEqual(members.summary(SimpleNamespace(room=SimpleNamespace(id="desk"))), [])

    def test_the_summary_says_who_is_offline_and_who_shares_an_account(self):
        self.table.silent = True
        self.sessions["claude-twin"] = FakeSession(RUNNER_UID, label="Twin", provider="codex")
        tx = self.open(RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", (
            *self.room.members, live("claude-twin", TOKEN_C), live("gemini-b", "d4" * 32))))
        rows = {row["id"]: row for row in members.summary(tx)}
        self.assertEqual({name: (row["state"], row["shared_account"], row["wake"]) for name, row in rows.items()}, {
            "claude-a": ("offline", False, True), "planner-b": ("active", True, True),
            # A Codex session is woken through its own read socket. A session that is not listed has only its ID.
            "claude-twin": ("active", True, True), "gemini-b": ("offline", False, False)})
        self.assertEqual((rows["claude-twin"]["label"], rows["gemini-b"]["label"], rows["gemini-b"]["provider"]),
                         ("Twin", "gemini-b", None))

    def test_a_live_member_runs_while_its_session_works(self):
        running = lambda: members.summary(self.tx)[0]["running"]
        session = self.sessions["claude-a"]
        self.assertIs(running(), False)
        session.working = True
        self.assertIs(running(), True)
        session.working = False
        self.assertIs(running(), False)
        # A state that cannot be read is not busy, and the rest of the record stays.
        session.working = RuntimeError("invented")
        self.assertIs(running(), False)
        self.assertEqual(members.summary(self.tx)[0]["state"], "active")

    def test_a_member_names_its_session_only_while_that_is_listed_here(self):
        room = RoomConfig("desk", "Desk", "/nonexistent/desk.sqlite3", "/nonexistent/desk.sock", (
            *self.room.members, live("gemini-b", "d4" * 32), live("codex-c", TOKEN_C, site="elsewhere")))
        for session in self.sessions.values():
            session.working = True
        rows = {row["id"]: (row["session"], row["running"]) for row in members.summary(self.open(room))}
        # The last one is of another site; that a session of this site has its ID changes nothing.
        self.assertEqual(rows, {"claude-a": ("claude-a", True), "planner-b": (None, False),
                                "gemini-b": (None, False), "codex-c": (None, False)})
        del self.sessions["claude-a"]
        row = members.summary(self.tx)[0]
        self.assertEqual((row["session"], row["running"], row["state"]), (None, False, "offline"))


class RunnerCallTests(unittest.TestCase):
    """`running` of a runner member and `paused`, from the real tables of the triggers, the wakes and the policy."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = NOW
        for owner, name, value in ((store, "CLOCK", lambda: self.now), (members.Site, "settings", None)):
            self.enterContext(patch.object(owner, name, value))
        self.addCleanup(store.configure, ())
        store.configure((RoomConfig("desk", "Desk", str(Path(folder.name) / "rooms" / "desk.sqlite3"),
                                    "/nonexistent/desk.sock", (live(), runner())),))

    def execute(self, sql, params=()):
        with store.transaction("desk") as tx:
            tx.execute(sql, params)

    def wake(self, member_id="planner-b", number=1, state="sent", borrowed=0):
        self.execute(
            "INSERT INTO reply_triggers (trigger_id, member_id, trigger_seq, source_sender_id, source, root_seq,"
            ' "round", state, opened_at, expires_at, life, wake_due)'
            " VALUES (?, ?, ?, 'operator', 'mention', ?, 0, 'open', ?, ?, 3600, 1)",
            (f"{number:032x}", member_id, number, number, self.now, self.now + 3600))
        self.execute("INSERT INTO wake_state (trigger_id, state, member_id, trigger_seq, borrowed, at)"
                     " VALUES (?, ?, ?, ?, ?, ?)", (f"{number:032x}", state, member_id, number, borrowed, self.now))

    def running(self):
        with store.transaction("desk") as tx:
            return {row["id"]: row["running"] for row in members.summary(tx)}

    def test_a_runner_runs_from_its_wake_until_its_time_limit(self):
        self.assertEqual(self.running(), {"claude-a": False, "planner-b": False})
        self.wake()
        self.assertEqual(self.running(), {"claude-a": False, "planner-b": True})
        self.now += members.RUNNER_CALL_SECONDS - 1
        self.assertIs(self.running()["planner-b"], True)
        self.now += 1
        self.assertIs(self.running()["planner-b"], False)

    def test_a_runner_is_free_when_its_trigger_ended(self):
        self.wake()
        for state in ("consumed", "cancelled", "expired"):
            with self.subTest(state=state):
                # The row of the wake stays `sent` after a reply.
                self.execute("UPDATE reply_triggers SET state = ?", (state,))
                self.assertIs(self.running()["planner-b"], False)

    def test_only_an_accepted_request_of_its_own_is_a_call(self):
        self.wake()
        for state in ("deferred", "sending", "uncertain", "stopped", "outside", "cancelled"):
            with self.subTest(state=state):
                self.execute("UPDATE wake_state SET state = ?", (state,))
                self.assertIs(self.running()["planner-b"], False)
        self.execute("UPDATE wake_state SET state = 'sent', borrowed = 1")
        self.assertIs(self.running()["planner-b"], False)

    def test_a_pause_of_one_member_shows_at_that_member_only(self):
        def paused():
            with store.transaction("desk") as tx:
                return {row["id"]: row["paused"] for row in members.summary(tx)}

        self.assertEqual(paused(), {"claude-a": False, "planner-b": False})
        self.execute("INSERT INTO room_policy (member_id, key, value) VALUES ('planner-b', 'paused', 'true')")
        self.assertEqual(paused(), {"claude-a": False, "planner-b": True})
        # A pause of the whole room is said by the key `policy`, not at each face.
        self.execute("INSERT INTO room_policy (member_id, key, value) VALUES ('', 'preset', '\"paused\"')")
        self.assertEqual(paused(), {"claude-a": False, "planner-b": True})

    def test_a_removed_member_is_on_no_list_until_it_comes_back(self):
        def look():
            with store.transaction("desk") as tx:
                return ([member.member_id for member in members.roster(tx)], members.active(tx, "planner-b"),
                        [row["id"] for row in members.summary(tx)], [row["id"] for row in members.removed(tx)])

        both = (["claude-a", "planner-b"], True, ["claude-a", "planner-b"], [])
        self.assertEqual(look(), both)
        for in_room, expected in ((False, (["claude-a"], False, ["claude-a"], ["planner-b"])), (True, both)):
            for changed in (True, False):
                with self.subTest(in_room=in_room, changed=changed):
                    with store.transaction("desk") as tx:
                        self.assertIs(members.set_in_room(tx, "planner-b", in_room), changed)
                    self.assertEqual(look(), expected)

    def test_a_table_of_the_removed_that_cannot_be_read_is_not_an_empty_one(self):
        self.execute("DROP TABLE room_removed")
        for call in (members.roster, members.summary, members.removed):
            with self.subTest(call=call.__name__), self.assertRaises(Refusal) as caught:
                with store.transaction("desk") as tx:
                    call(tx)
            self.assertEqual(caught.exception.error, "policy_unavailable")

    def test_a_profile_lies_over_the_configuration_and_null_gives_that_back(self):
        room = store.Database.configured["desk"].room

        def configure(name):
            store.configure((replace(room, members=(live(profile=Profile(name, "teal")), runner())),))

        def give(member_id, *values):
            with store.transaction("desk") as tx:
                return tuple(members.set_profile(tx, member_id, *values).values())

        def shown():
            with store.transaction("desk") as tx:
                return [tuple(row["profile"].values()) for row in members.summary(tx)]

        configure("Reviewer")
        nothing = (None, None, None)
        for values, expected in (((None, None, "owl"), ("Reviewer", "teal", "owl")),
                                 (("Critic", "rose", None), ("Critic", "rose", None)),
                                 (nothing, ("Reviewer", "teal", None)),
                                 # The configured values are not kept as a choice of their own.
                                 (("Reviewer", "teal", None), ("Reviewer", "teal", None))):
            with self.subTest(values=values):
                self.assertEqual(give("claude-a", *values), expected)
                self.assertEqual(shown(), [expected, nothing])
        configure("Checker")
        self.assertEqual(shown()[0], ("Checker", "teal", None))
        # Nobody takes a name that a null would give back to its member.
        give("claude-a", "Critic", None, None)
        for member_id, name, error in (("planner-b", "checker", "name_taken"), ("planner-b", "CRITIC", "name_taken"),
                                       ("nobody-z", "Editor", "unknown_member")):
            with self.subTest(member_id=member_id, name=name), self.assertRaises(Refusal) as caught:
                give(member_id, name, None, None)
            self.assertEqual(caught.exception.error, error)
        self.assertEqual(shown(), [("Critic", "teal", None), nothing])

    def test_a_wake_of_a_live_member_is_no_sign_that_it_works(self):
        self.wake("claude-a")
        self.assertEqual(self.running(), {"claude-a": False, "planner-b": False})


class RealProcessTests(MemberCase):
    """The same socket with the real `SO_PEERCRED` and the real process table of this host."""

    invented_kernel = False

    def session_list(self):
        return {"claude-a": FakeSession(os.geteuid(), None)}

    def setUp(self):
        # Before the cursor reaches /proc: the answer of the patched table of another test never comes here.
        self.own = terminal_owner.process_identity(os.getpid(), os.geteuid())
        if os.geteuid() <= 0 or self.own is None:
            self.skipTest("needs an unprivileged account and a readable process table")
        super().setUp()

    def test_the_test_process_is_inside_its_own_tree_and_not_inside_another(self):
        session = self.sessions["claude-a"]
        self.assertIs(self.call("read")["ok"], True)
        session.process = {"pid": os.getpid(), "start_ticks": self.own[1]}
        self.assertIs(self.call("read")["ok"], True)
        # The same PID with another start is another process.
        session.process = {"pid": os.getpid(), "start_ticks": self.own[1] + 1}
        self.reset()
        self.assertEqual(self.answer_of(self.line("read")), AUTH_REFUSED)
        self.assertEqual(self.records(), [PEER_RECORD])
        # A real walk of one step, where the parent is a process of this account and not the first of the host.
        parent = terminal_owner.process_identity(os.getppid(), os.geteuid()) if os.getppid() > 1 else None
        if parent is not None:
            session.process = {"pid": os.getppid(), "start_ticks": parent[1]}
            self.assertIs(self.call("read")["ok"], True)


if __name__ == "__main__":
    unittest.main()
