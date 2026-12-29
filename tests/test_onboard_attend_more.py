"""The restart tests of `test_onboard_attend.py`, split so that each file stays under 600 working lines.

The base case `World`, the helpers and the module constants stay in `test_onboard_attend.py`; this file imports them
from there. The base case holds no test of its own, so none runs twice. `RelinkTests` ends that agent and starts one
again in the same tmux session, as a restart of a session does (docs/designs/relink-after-a-restart.md). The rule that
the helper adds and the command that `join` starts are tested here too.
"""

import io
import json
import os
import re
import secrets
import select
import shutil
import signal
import socket
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room.onboard import ask_server, attend, join, member_files, paths, permission_rule
from parlor_room.room.wake_paste import WAKE_LINE
from parlor_room.terminal_gate import Gate
from parlor_room.terminal_owner import NO_RECEIPT, NONE, OPEN, OTHER_CONVERSATION, TWO, USED
from test_onboard_attend import AGENT_ID, NO, WAIT, YES, World, needs_host


# One row for each restart of the session. What a row can say:
#   clock    False: no look comes by the clock, so only an input or the test's own call looks
#   starts   the helper starts while the session is away; else it runs while the agent ends and starts again
#   server   False: the tmux server ends too, and the agent starts again in a new one, which has no owner tag
#   folder   False: the sockets lie below XDG_RUNTIME_DIR, and their folder is gone when the helper starts
#   config   the conversation lies in another folder than `~/.claude`, which only the new process names
#   cleared  before the restart: `/clear`, and one message in the new conversation
#   first    the transcript comes after the registration, and no wake made it
#   replaced another file lies at the path of the transcript when the agent starts again
#   held     `join` or `leave` holds the lock of the files at the first look
#   again    how the agent starts again (`World.agent_command`); second: and one more like it in a second pane
#   poll     the page asks `status` before the helper looked
#   word     the session is not taken, and both sockets say this word; without it the new process is linked
#   trial, version: the rows with a course of their own
RESTARTS = {
    "the same conversation": {},
    "an input search finds it first": {"clock": False},
    "a status poll before the look": {"clock": False, "server": False, "poll": True},
    "another program under the name": {"clock": False, "again": {"program": "other"}, "word": NONE},
    "a second pane that fits": {"clock": False, "second": True, "word": TWO},
    "a new process with another conversation": {"clock": False, "again": {"session": "session-b"},
                                                "word": OTHER_CONVERSATION},
    "a first file that no wake proved": {"clock": False, "first": True, "word": NONE},
    "another file in the place of the transcript": {"clock": False, "replaced": True, "word": NONE},
    "the files are held at the first look": {"clock": False, "held": True},
    "a helper that starts while the session is away": {"starts": True},
    "a helper that starts with no tmux server": {"starts": True, "server": False},
    "a helper that starts with no socket folder": {"starts": True, "folder": False},
    "a helper that starts with another CLAUDE_CONFIG_DIR": {"starts": True, "config": True},
    "a helper that starts after a clear with a message": {"starts": True, "cleared": True},
    "no record of the process": {"again": {"session": "session-x", "record": False}, "trial": True},
    "another version": {"version": True},
}


@needs_host
class RelinkTests(World):
    """The helper outlasts its session and links it again. Each row of `RESTARTS` is one test."""

    def three(self):
        """The three files that name the process of the agent."""
        return {"session": self.read("session.json"), "member": self.read("member.json"), "link": self.link()}

    def all_typed(self):
        """Every line that any agent got, in whatever conversation."""
        return [line for path in sorted(self.root.rglob("*.jsonl")) for line in self.typed(path)]

    def owner_tag(self):
        return self.tmux("show-options", "-s", "-q", "-v", "@parlor_room_owner")

    def end_agent(self):
        os.kill(self.pid, signal.SIGKILL)
        self.until(lambda: member_files.read_stat(self.pid) is None, "the agent did not end")

    def start_again(self, server=True, second=False, **how):
        """Another process in the session of the agent: in its pane, or in a new tmux server at the same path."""
        if not server:
            return self.new_session(tagged=False, **how)
        command, started = self.agent_command(**how)
        self.tmux("respawn-pane", "-k", "-c", str(self.work), "-t", self.pane, command)
        process = self.took(started)
        if second:
            command, started = self.agent_command(**how)
            self.tmux("split-window", "-d", "-h", "-t", self.pane, "-c", str(self.work), command)
            self.until(started.exists, "the second agent did not start")
        return process

    def sockets_below_runtime(self):
        runtime = self.root / "runtime"
        runtime.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(runtime)}))
        folder = paths.socket_folder()
        folder.mkdir(mode=0o700)
        self.write_socket, self.wake_socket = folder / "rivet-write", folder / "rivet-wake"
        self.write_files()
        return folder

    def wake_alone(self):
        """A wake that did not meet a look of the helper at the input lock."""
        while (answer := self.wake()).get("reason") == "busy":
            time.sleep(0.05)
        return answer

    def restart(self, clock=True, starts=False, server=True, folder=True, config=False, cleared=False, first=False,
                replaced=False, held=False, second=False, poll=False, trial=False, version=False, again=None,
                word=None):
        self.server.then = YES
        pace = 0.2 if clock else 3600
        self.enterContext(patch.multiple(attend, LOOK_SECONDS=pace, AWAY_LOOK_SECONDS=pace))
        if version:
            return self.other_version()
        again = dict(again or {})
        sockets = None if folder else self.sockets_below_runtime()
        if config:
            self.config = self.root / "other-claude"
            self.first_row()
            self.write_files()
            again["config"] = str(self.config)
        if first:
            self.transcript.unlink()
        helper = None if starts and not cleared else self.start_helper()
        if cleared:
            self.clear("session-b")
            self.transcript = self.project / "session-b.jsonl"
            self.until(lambda: self.link()["transcript"] == str(self.transcript), "the helper did not follow the clear")
            self.assertIs(self.send("After the clear.", transcript="new").get("accepted"), True)
            self.until(lambda: self.read("session.json")["transcript"] == str(self.transcript),
                       "the registration did not get the new conversation")
            again["session"] = "session-b"
        value = secrets.token_hex(16)
        generation = value if helper is None else self.ask_gate(self.write_socket, type="status")["generation"]
        before, earlier = self.three(), [] if first else self.typed()

        if starts and helper is not None:
            helper.end()
            helper = None
        self.end_agent()
        if first:
            self.first_row()
        if replaced:
            other = self.transcript.with_suffix(".new")
            shutil.copyfile(self.transcript, other)
            other.replace(self.transcript)
        if not server:
            self.tmux("kill-server")
        if sockets is not None:
            shutil.rmtree(sockets)
        if helper is None:
            # A gate that was killed left the text of a message in a buffer with its process number.
            left = [f"parlor-room-probe-{pid}" for pid in (self.pid, os.getppid())] if server else []
            for name in left:
                self.tmux("set-buffer", "-b", name, "The text of a message.")
            helper = self.start_helper()
            self.until(lambda: self.away()[0], "a helper that started while its session is away said no word")
            # Only the buffer of a process that ended is deleted.
            self.assertEqual(self.tmux("list-buffers", "-F", "#{buffer_name}").split() if server else [], left[1:])
        process = self.start_again(server=server, second=second, **again)

        if poll:
            self.asked_before_the_look(helper, generation, before)
        if trial:
            return self.on_trial(helper, process, before)
        if word is not None:
            return self.not_taken(helper, word, before, again_at_start=first)
        if held:
            self.held_at_the_look(helper, before)
        self.linked(process, before, generation, earlier, by_input=not (clock or poll or held))
        if sockets is not None:
            self.assertEqual(stat.S_IMODE(sockets.stat().st_mode), 0o700)

    def linked(self, process, before, generation, earlier, by_input):
        """The three files name the new process in the form that `join` writes, a message of the generation from
        before is refused, and a new one is typed once."""
        wanted = {"session": {**before["session"], "owner_process": process, "pane": self.pane,
                              "automatic": {**before["session"]["automatic"], **self.pane_process}},
                  "member": {**before["member"], "owner_process": process},
                  "link": {**before["link"], "owner_process": process}}
        if by_input:
            # The page still holds the generation from before, and its send is the first that looks.
            old = self.send("For the process from before.")
        else:
            self.until(lambda: self.three() == wanted, "the three files do not name the new process")
            info = os.stat(self.transcript)
            old = self.ask_gate(self.write_socket, type="send", text="For the process from before.",
                                transcript=f"{info.st_dev}:{info.st_ino}", owner_generation=generation)
        self.assertIsNot(old.get("accepted"), True)
        self.assertEqual((self.three(), self.owner_tag()), (wanted, self.tag))
        sent, woke = self.send("For the new process."), self.wake()
        self.assertEqual((sent.get("accepted"), woke.get("accepted")), (True, True))
        self.assertEqual((self.all_typed(), self.box()), ([*earlier, "For the new process.", WAKE_LINE], ">"))

    def asked_before_the_look(self, helper, generation, before):
        """A question of the page only reads: the search, the files, the tag and the records of the switch are the
        helper's own look."""
        def seen():
            return self.three(), self.owner_tag(), self.log.getvalue().count("helper_switch")

        # The switch of an input would write a record of this change.
        self.server.then = NO
        was = seen()
        status, asked = (self.ask_gate(path, type="status") for path in (self.write_socket, self.wake_socket))
        self.assertEqual((status.get("generation"), status.get("available"), asked.get("available"), seen()),
                         (generation, False, False, was))
        self.assertEqual(was[:2], (before, ""))
        self.server.then = YES
        helper.look()

    def held_at_the_look(self, helper, before):
        """While `join` or `leave` holds the files, a look writes nothing and sends no note. The next one does both, and
        the one after it sends no second note."""
        def notes():
            return self.log.getvalue().count("wake_idle")

        with member_files.locked():
            helper.look()
            self.assertEqual((self.three(), notes()), (before, 0))
        helper.look()
        helper.look()
        self.assertEqual(notes(), 1)

    def not_taken(self, helper, word, before, again_at_start):
        """Nothing is written and nothing is typed, and both sockets say why."""
        helper.look()
        self.assertEqual(self.away(), (word, word))
        sent, woke = self.send("For nobody."), self.wake()
        self.assertEqual((sent.get("accepted"), woke.get("accepted"), self.three(), self.all_typed()),
                         (False, False, before, []))
        if again_at_start:
            # The registration is the file from before, so the next start proves nothing either.
            helper.end()
            self.start_helper()
            self.assertEqual((self.wake().get("accepted"), self.three(), self.all_typed()), (False, before, []))

    def on_trial(self, helper, process, before):
        """No record says which conversation the new process runs. So the relink is on trial: the member file waits,
        one line at most reaches the process, and without its receipt nothing more is typed, whatever starts again."""
        session = {**before["session"], "owner_process": process, "pane": self.pane, "trial": OPEN,
                   "automatic": {**before["session"]["automatic"], **self.pane_process}}
        waiting = {"session": session, "member": before["member"], "link": {**before["link"], "owner_process": process}}
        self.until(lambda: self.three() == waiting, "the relink is not on trial")
        helper.end()
        helper = self.start_helper()
        with member_files.locked():
            # The word `used` cannot reach the disk, so nothing is pasted, and the trial keeps its one input.
            self.assertEqual((self.wake_alone().get("accepted"), self.three(), self.all_typed(), self.box()),
                             (False, waiting, [], ">"))
        # The wake that was refused took a place of the limits.
        (self.folder / "wake.stamp").unlink(missing_ok=True)
        used = {**waiting, "session": {**session, "trial": USED}}
        self.assertEqual((self.wake_alone().get("accepted"), self.three()), (False, used))
        helper.end()
        self.start_helper()
        self.until(lambda: self.away() == (NO_RECEIPT, NO_RECEIPT), "a used trial does not say that no receipt came")
        sent, woke = self.send("A second line."), self.wake()
        self.assertEqual((sent.get("accepted"), woke.get("accepted"), self.three(), self.all_typed()),
                         (False, False, used, [WAKE_LINE]))

    def looks_by_hand(self):
        """No look comes by the clock but the first one of a helper, which is over when `start_helper` returns. Each look
        and each input then counts once, so the short limits of the product for tmux, for the server and for a send do not
        end one on a busy machine: `HelperTests` has the case of a server that is too slow."""
        self.server.then = YES
        self.enterContext(patch.object(attend.Helper, "pause", return_value=None))
        call = Gate.call

        def patient_call(gate, *words, data=None, timeout=None):
            return call(gate, *words, data=data, timeout=WAIT)

        self.enterContext(patch.multiple(Gate, call=patient_call, send_seconds=WAIT))
        self.enterContext(patch.object(ask_server, "ASK_SECONDS", WAIT))

        def wait_for_the_line(handler):
            select.select([handler.request], [], [], WAIT)

        # A gate gives its caller half a second from the connection to the line. Its clock starts at the line here.
        self.enterContext(patch.object(socketserver.BaseRequestHandler, "setup", wait_for_the_line))

    def test_the_pin_of_a_first_file_outlasts_each_write_and_each_start_of_the_helper(self):
        """The conversation got its file after the registration. The file that was pinned then is the only one, also
        after `session.json` was written again and another helper started."""
        self.looks_by_hand()
        self.transcript.unlink()
        helper = self.start_helper()
        self.assertIs(self.send("The first message.", transcript="new").get("accepted"), True)
        helper.look()
        # A second name keeps the pinned file: a disk may give the number of a deleted file to the next copy.
        os.link(self.transcript, self.transcript.with_suffix(".pinned"))
        note = "wake.stamp.first"
        # Whether the helper starts again, whether another file takes the place of the transcript, whether the helper
        # ended between the note and the registration, and whether the new process is linked.
        for name, starts, replaced, between, taken in (
                ("the first start with the file", True, False, False, True),
                ("a relink of a running helper", False, False, False, True),
                ("a start after a relink", True, False, False, True),
                ("a start after a write that broke off", True, False, True, True),
                ("another file", True, True, False, False),
                ("another file after a write that broke off", True, True, True, False)):
            with self.subTest(name):
                self.end_agent()
                if starts:
                    helper.end()
                if replaced:
                    other = self.transcript.with_suffix(".new")
                    shutil.copyfile(self.transcript, other)
                    other.replace(self.transcript)
                if between:
                    held = {key: value for key, value in self.read(note).items() if key != "before"}
                    self.put(note, {**held, "registration": [1, 1, 1], "before": held})
                before = self.three()
                if starts:
                    helper = self.start_helper()
                process = self.start_again()
                helper.look()
                if taken:
                    self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)
                else:
                    self.assertEqual((self.three(), self.away()), (before, (NONE, NONE)))

    def test_a_relink_keeps_its_transcript_pin_across_a_helper_restart(self):
        """A relink that rewrites `session.json` carries the pinned file identity across the rewrite, so a restarted
        helper still relinks with the original file and refuses a copy with the same dated rows."""
        self.looks_by_hand()
        helper = self.start_helper()
        self.end_agent()
        process = self.start_again()
        helper.look()
        self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)

        # The process lives while the helper starts again over a copy: no look takes the copy for the pinned file.
        helper.end()
        before, kept = self.three(), self.transcript.with_suffix(".kept")
        self.transcript.rename(kept)
        shutil.copyfile(kept, self.transcript)
        helper = self.start_helper()
        helper.look()
        self.assertEqual((self.wake().get("reason"), self.three(), self.all_typed()), ("unavailable", before, []))
        helper.end()
        kept.replace(self.transcript)

        # With the pinned file in its place, the next helper links the session again.
        self.end_agent()
        helper = self.start_helper()
        process = self.start_again()
        helper.look()
        self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)

        self.end_agent()
        helper.end()
        other = self.transcript.with_suffix(".new")
        shutil.copyfile(self.transcript, other)
        other.replace(self.transcript)
        before = self.three()
        helper = self.start_helper()
        self.start_again()
        self.not_taken(helper, NONE, before, again_at_start=False)

    def test_a_gemini_relink_keeps_its_transcript_pin_across_a_helper_restart(self):
        self.looks_by_hand()
        self.end_agent()
        self.process = self.start_again(program="gemini", record=False)
        self.write_files()
        self.put("agent.json", {**self.read("agent.json"), "program": "gemini"})
        self.put("session.json", {**self.read("session.json"), "provider": "gemini"})
        helper = self.start_helper()
        self.end_agent()
        process = self.start_again(program="gemini", record=False)
        helper.look()
        self.assertEqual(self.read("session.json")["owner_process"], process)
        self.assertEqual(self.read("session.json")["trial"], OPEN)

        helper.end()
        kept = self.transcript.with_suffix(".kept")
        self.transcript.rename(kept)
        shutil.copyfile(kept, self.transcript)
        helper = self.start_helper()
        self.assertEqual(self.ask_gate(self.wake_socket, type="status")["reason"], "unavailable")
        kept.replace(self.transcript)
        self.assertTrue(helper.pinned())

    def test_a_helper_repairs_a_link_that_was_left_on_the_old_process(self):
        """A helper that stopped after it renamed `session.json` and `member.json` repairs the link at its next start
        and sends one `idle` note."""
        self.looks_by_hand()
        old = self.process
        self.end_agent()
        process = self.start_again()
        session = self.read("session.json")
        self.put("session.json", {**session, "owner_process": process, "pane": self.pane,
                                  "automatic": {**session["automatic"], **self.pane_process}})
        self.put("member.json", {**self.read("member.json"), "owner_process": process})
        wanted = {**self.link(), "owner_process": process}
        self.assertEqual(self.link()["owner_process"], old)

        helper = self.start_helper()
        self.until(lambda: self.link() == wanted and self.log.getvalue().count("wake_idle") == 1,
                   "the helper did not repair the link and send one idle note")
        helper.look()
        self.assertEqual((self.link(), self.log.getvalue().count("wake_idle"), self.server.asks), (wanted, 1, 1))

    def test_the_link_waits_for_the_two_files_of_the_owner(self):
        """`join` or `leave` holds the files while the session comes back and gets another conversation, which has no
        file yet. The link alone is not written; with the file all three are."""
        self.looks_by_hand()
        helper = self.start_helper()
        helper.look()
        before = self.three()
        self.end_agent()
        process = self.start_again()
        with member_files.locked():
            helper.look()
            self.clear("session-b")
            helper.look()
        helper.look()
        self.assertEqual(self.three(), before)
        self.transcript = self.project / "session-b.jsonl"
        self.assertIs(self.send("After the clear.", transcript="new").get("accepted"), True)
        helper.look()
        after = self.three()
        self.assertEqual([row["owner_process"] for row in after.values()], [process] * 3)
        self.assertEqual([after[name]["transcript"] for name in ("session", "link")], [str(self.transcript)] * 2)

    def test_the_link_waits_also_on_a_busy_machine(self):
        """The same course while the first look of the helper's own thread comes late, and while each answer of the
        server takes longer than the product waits for it."""
        look, test, looks = attend.Helper.look, threading.get_ident(), []

        def late_look(helper):
            own = threading.get_ident() == test
            if not own:
                time.sleep(0.5)
            look(helper)
            looks.append("test" if own else "helper")

        self.enterContext(patch.object(attend.Helper, "look", late_look))
        with self.server_is(delay=ask_server.ASK_SECONDS + 0.1):
            self.test_the_link_waits_for_the_two_files_of_the_owner()
        # The one look by the clock was over before the test did anything.
        self.assertEqual((looks[0], looks.count("helper")), ("helper", 1))

    def test_each_delay_of_a_busy_machine_alone_breaks_the_course(self):
        """The counterpart of the test above: what happens without the wait for the first look, and with the limits of
        the product for an answer and for a request. Each delay alone breaks one assert of the course, and nothing
        else differs."""
        limit, begin = ask_server.ASK_SECONDS, socketserver.BaseRequestHandler.setup
        self.looks_by_hand()
        # The first look of the helper's thread comes when the session is back: it writes the three files at once, and
        # the course wants them as they were before.
        hold = threading.Event()
        helper = self.start_helper(hold)
        before = self.three()
        self.end_agent()
        process = self.start_again()
        self.assertEqual(self.three(), before)
        hold.set()
        helper.looked.result(timeout=WAIT)
        self.assertNotEqual(self.three(), before)
        self.assertEqual([row["owner_process"] for row in self.three().values()], [process] * 3)

        # An answer of the server that takes longer than the limit is a no: the message is not typed, so the new
        # conversation gets no file. The same answer with a longer limit is a yes.
        self.clear("session-b")
        helper.look()
        self.transcript = self.project / "session-b.jsonl"
        with self.server_is(delay=limit + 0.1):
            for seconds, typed in ((limit, False), (WAIT, True)):
                with self.subTest(limit=seconds), patch.object(ask_server, "ASK_SECONDS", seconds):
                    sent = self.send("After the clear.", transcript="new")
                    self.assertEqual((sent.get("accepted"), self.transcript.exists()), (typed, typed))

        # A caller that is held between its connection and its line gets a no before it asked anything. A gate that
        # waits for the line is silent until then, and answers it.
        for name, setup, seconds, early in (("the limit of the product", begin, WAIT, True),
                                            ("a wait for the line", socketserver.BaseRequestHandler.setup, 0.8, False)):
            with (self.subTest(name), patch.object(socketserver.BaseRequestHandler, "setup", setup),
                  socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel):
                channel.settimeout(WAIT)
                channel.connect(str(self.write_socket))
                self.assertEqual(bool(select.select([channel], [], [], seconds)[0]), early)
                if not early:
                    channel.sendall(json.dumps({"id": secrets.token_hex(16), "type": "status"}).encode() + b"\n")
                with channel.makefile("rb") as stream:
                    self.assertEqual("generation" in json.loads(stream.readline()), not early)

    def other_version(self):
        """Another version on the disk ends the helper with status 0, and what keeps it starts the new code."""
        value = [secrets.token_hex(4)]
        self.enterContext(patch.object(attend, "version", lambda: value[0]))
        self.enterContext(patch.object(attend, "Log", io.StringIO))
        ended = []
        thread = threading.Thread(target=lambda: ended.append(attend.run(SimpleNamespace(id=AGENT_ID))), daemon=True)
        thread.start()
        self.until(self.answers, "the helper did not start")
        value[0] = secrets.token_hex(5)
        thread.join(WAIT)
        self.assertEqual((ended, list(self.sockets.glob("rivet-*"))), ([0], []))


for name, row in RESTARTS.items():
    setattr(RelinkTests, "test_" + re.sub(r"\W+", "_", name),
            lambda self, row=row: self.restart(**row))


class RuleTests(unittest.TestCase):
    """`permission_rule.add`: what it writes, and what it leaves alone."""

    OTHERS = {"env": {"A": "1"}, "permissions": {"deny": ["Bash(rm:*)"], "allow": ["Bash(ls:*)"]}, "model": "kite"}

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="rule-"))).resolve()
        self.count = 0

    def place(self, text=None, mode=0o644):
        """A working folder of its own, with this text as its settings; the folder, the file and the note."""
        self.count += 1
        work = self.root / f"work-{self.count}"
        (work / ".claude").mkdir(parents=True)
        path = work / ".claude" / "settings.local.json"
        if text is not None:
            path.write_text(text)
            path.chmod(mode)
        return work, path, self.root / f"rule-{self.count}.json"

    def test_the_rule_is_added_once_and_every_other_key_stays(self):
        work, path, note = self.place()
        path.parent.rmdir()  # No file and no folder for it.
        for run, word in (("first", permission_rule.ADDED), ("second", permission_rule.THERE)):
            with self.subTest(run):
                self.assertEqual(permission_rule.add(str(work), note), word)
                self.assertEqual(json.loads(path.read_text()), {"permissions": {"allow": [permission_rule.RULE]}})
                self.assertEqual(json.loads(note.read_text()), {"file": str(path), "rule": permission_rule.RULE})
        self.assertIsNone(permission_rule.fault(str(work)))

        work, path, note = self.place(json.dumps(self.OTHERS), 0o600)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.ADDED)
        found = json.loads(path.read_text())
        wanted = {**self.OTHERS, "permissions": {"deny": ["Bash(rm:*)"], "allow": ["Bash(ls:*)", permission_rule.RULE]}}
        self.assertEqual((found, list(found), list(found["permissions"])), (wanted, list(self.OTHERS), ["deny", "allow"]))
        self.assertEqual((stat.S_IMODE(path.stat().st_mode), [entry.name for entry in path.parent.iterdir()]),
                         (0o600, [path.name]))
        self.assertTrue(note.exists())

    def test_a_rule_that_was_there_is_not_ours(self):
        text = json.dumps({"permissions": {"allow": [permission_rule.RULE, "Bash(ls:*)"]}})
        work, path, note = self.place(text)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.THERE)
        self.assertEqual((path.read_text(), note.exists()), (text, False))

    def test_a_damaged_file_and_a_link_stay_as_they_are(self):
        for name, text in (("not JSON", '{"permissions": '), ("a list", "[]"), ("empty", ""),
                           ("permissions of another form", '{"permissions": ["all"]}'),
                           ("an allow of another form", '{"permissions": {"allow": "all"}}')):
            with self.subTest(name):
                work, path, note = self.place(text)
                self.assertEqual(permission_rule.add(str(work), note), permission_rule.DAMAGED)
                self.assertEqual((path.read_text(), note.exists(), [entry.name for entry in path.parent.iterdir()]),
                                 (text, False, [path.name]))
                self.assertIn(str(path), permission_rule.fault(str(work)))

        elsewhere = self.root / "elsewhere.json"
        text = json.dumps(self.OTHERS)
        elsewhere.write_text(text)
        work, path, note = self.place()
        path.symlink_to(elsewhere)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.LINK)
        self.assertEqual((elsewhere.read_text(), path.is_symlink(), note.exists()), (text, True, False))
        self.assertIsNotNone(permission_rule.fault(str(work)))

        work, path, note = self.place()
        folder = self.root / "folder"
        folder.mkdir()
        path.parent.rmdir()
        path.parent.symlink_to(folder)
        self.assertEqual(permission_rule.add(str(work), note), permission_rule.LINK)
        self.assertEqual((list(folder.iterdir()), note.exists()), ([], False))
        self.assertIsNotNone(permission_rule.fault(str(work)))

    def test_a_rule_that_the_person_added_behind_a_link_is_no_fault(self):
        text = json.dumps({"permissions": {"allow": [permission_rule.RULE]}})
        for name in ("the file", "the folder"):
            with self.subTest(name):
                work, path, _ = self.place()
                target = self.root / f"target-{self.count}"
                target.mkdir()
                if name == "the file":
                    real = target / "other.json"
                    path.symlink_to(real)
                else:
                    real = target / path.name
                    path.parent.rmdir()
                    path.parent.symlink_to(target)
                self.assertIsNotNone(permission_rule.fault(str(work)))
                real.write_text(text)
                self.assertIsNone(permission_rule.fault(str(work)))


class CommandTests(unittest.TestCase):
    def test_the_command_that_join_starts_is_a_command_of_parlor_room(self):
        # `join` starts the helper with this command line. The folder of the agents is empty, so the helper says so.
        with tempfile.TemporaryDirectory() as folder:
            environment = {**os.environ, "HOME": folder, "PYTHONPATH": str(Path(attend.__file__).parents[2])}
            for name in [name for name in environment if name.startswith(("PARLOR_", "XDG_"))]:
                del environment[name]
            command = join.helper_command("moss")
            self.assertEqual(command[-2:], ["attend", "moss"])
            ended = subprocess.run([part for part in command if part != "-P"], env=environment, cwd=folder,
                                   capture_output=True, text=True, timeout=60)
        self.assertEqual(ended.returncode, 1, ended.stderr)
        self.assertNotIn("invalid choice", ended.stderr)
        self.assertIn(attend.NOT_LINKED.format(id="moss"), ended.stderr + ended.stdout)


del World


if __name__ == "__main__":
    unittest.main()
