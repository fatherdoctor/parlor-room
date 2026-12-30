"""`GET /api/agents` and the four changes of the tap, over a real server (design first-install.md, sections 4.1 and
4.2): each field of the list and its order, each route in each state, each refusal, the audit record, and who can
change a power at all.

tests/test_agent_tokens.py has the base case, the states and the member socket. Every name and value is invented.
"""

import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from parlor_room.onboard import powers
from parlor_room.routes import Device
from parlor_room.transcript import process_start
from test_agent_tokens import TapCase
from test_registry import OWNER, ROOT

ALLOW = {"handle": "pebble", "write": True, "wake": True}


class AllowCase(TapCase):
    def setUp(self):
        super().setUp()
        self.turn = 0

    def post(self, word, name="rivet", **fields):
        return self.call(f"/api/agents/{word}", {"agent": name, **fields})

    def rows(self):
        status, answer = self.call("/api/agents")
        self.assertEqual(status, 200, answer)
        return answer["agents"]

    def row(self, name):
        return next(row for row in self.rows() if row["id"] == name)

    def reach(self, state):
        """A new agent Rivet in this state: the same ID with another hash asks anew."""
        self.turn += 1
        self.link("rivet", turn=self.turn, label="Juniper",
                  asks={"program": "claude", "folder": "~/work/scout", "wake": True})
        for word in {"asks": (), "not_now": ("not-now",), "allowed": ("allow",), "taken_back": ("allow", "take-back")}[state]:
            self.assertEqual(self.tap(word, "rivet", **(ALLOW if word == "allow" else {}))[0], 200)
        self.assertEqual(self.state("rivet"), state)


class ChangeTests(AllowCase):
    def test_each_route_in_each_state_and_its_audit_record(self):
        bodies = {"allow": ALLOW, "not-now": {}, "powers": {"write": False}, "take-back": {}}
        # The route, the state before, and then the status, the state after and the word of the audit record.
        table = {
            "allow": {"asks": (200, "allowed", "write_wake"), "not_now": (200, "allowed", "write_wake"),
                      "taken_back": (200, "allowed", "write_wake"), "allowed": (409, "allowed", "answered")},
            "not-now": {"asks": (200, "not_now", "none"), "not_now": (200, "not_now", "none"),
                        "taken_back": (200, "taken_back", "none"), "allowed": (409, "allowed", "answered")},
            "powers": {"allowed": (200, "allowed", "wake"), "asks": (409, "asks", "answered"),
                       "not_now": (409, "not_now", "answered"), "taken_back": (409, "taken_back", "answered")},
            "take-back": {"allowed": (200, "taken_back", "none"), "taken_back": (200, "taken_back", "none"),
                          "asks": (409, "asks", "answered"), "not_now": (409, "not_now", "answered")}}
        for word, states in table.items():
            for before, (status, after, code) in states.items():
                with self.subTest(route=word, state=before):
                    self.reach(before)
                    found, answer = self.post(word, **bodies[word])
                    record = self.records()[-1]
                    # A refusal by the state shows the row as it is.
                    self.assertEqual((found, answer.get("error"), answer["agent"]["state"], self.state("rivet")),
                                     (status, None if status == 200 else "answered", after, after))
                    actor = self.settings.access.principal(self.device)
                    self.assertEqual(record, {"action": "agent_" + word.replace("-", "_"), "member_id": "rivet",
                                              "result": "accepted" if status == 200 else "refused", "code": code,
                                              "actor_id": actor.account_id, "device_id": actor.device_id})
        # No handle, no label and no folder is in a record.
        for word in ("Juniper", "pebble", "scout"):
            self.assertNotIn(word, self.log.getvalue())

    def test_each_refusal_has_its_word_and_changes_nothing(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.link("scout", send=False, asks={"program": "claude", "folder": "~/work/scout", "wake": False})
        self.link("kite", asks=None)
        self.allow("moss")
        registry = self.settings.registry
        # A handle of the configuration, and one that the catalog keeps for an agent that is away.
        registry.handles, registry.kept = {"desk": "configured"}, {"away": "garden"}
        cases = [
            ("allow", "nobody", ALLOW, 404, "unknown_agent"),
            ("allow", 7, ALLOW, 404, "unknown_agent"),
            ("take-back", "kite", {}, 404, "unknown_agent"),
            ("allow", "rivet", {**ALLOW, "write": "yes"}, 422, "invalid_setting"),
            ("allow", "rivet", {"handle": "pebble", "write": True}, 422, "invalid_setting"),
            ("powers", "moss", {}, 422, "invalid_setting"),
            ("powers", "moss", {"wake": 1}, 422, "invalid_setting"),
            *(("allow", "rivet", {**ALLOW, "handle": handle}, 422, "invalid_handle")
              for handle in ("x", "everyone", "a" * 21, "-rivet", 7, None)),
            # Of an agent that is allowed here, of a linked one, of the configuration, and one that is kept.
            *(("allow", "rivet", {**ALLOW, "handle": handle}, 409, "handle_taken")
              for handle in ("moss", "kite", "desk", "garden")),
            # Scout runs in a plain terminal: no switch can be on.
            ("allow", "scout", ALLOW, 409, "no_terminal"),
            ("allow", "scout", {**ALLOW, "write": False}, 409, "no_terminal")]
        before = self.rows()
        for word, name, body, status, error in cases:
            with self.subTest(route=word, agent=name, body=body):
                found, answer = self.post(word, name, **body)
                record = self.records()[-1]
                self.assertEqual((found, answer["error"], record["code"]), (status, error, error))
                # The ID of an agent that the site does not know is free text.
                self.assertEqual(record.get("member_id"), None if status == 404 else name)
                self.assertEqual(self.rows(), before)
        self.assertNotIn("nobody", self.log.getvalue())

    def test_the_page_takes_a_power_away_and_never_gives_one_that_is_missing(self):
        self.link("scout", send=False, asks={"program": "claude", "folder": "~/work/scout", "wake": False})
        self.link("juniper", asks={"program": "claude", "folder": "~/work/juniper", "wake": False})
        self.allow("scout", write=False, wake=False)
        for switch in ("write", "wake"):
            self.assertEqual(self.post("powers", "scout", **{switch: True})[1]["error"], "no_terminal")
        # The same agents of another account: its owner says what it can do, with the link.
        with patch.object(powers, "own_account", lambda: OWNER + 1):
            self.assertEqual(self.post("powers", "scout", write=True)[1]["error"], "owner_says_no")
            self.assertEqual(self.post("allow", "juniper", handle="juniper", write=True, wake=True)[1]["error"],
                             "owner_says_no")
            # An owner who gave one power: the page allows with it, and can turn it off.
            status, answer = self.post("allow", "juniper", handle="juniper", write=True, wake=False)
            self.assertEqual((status, {key: answer["agent"][key] for key in ("can_write", "can_wake", "why", "write", "wake")}),
                             (200, {"can_write": True, "can_wake": False, "why": "owner_says_no", "write": True, "wake": False}))
            self.assertEqual(self.post("powers", "juniper", write=False)[1]["agent"]["write"], False)
            self.assertEqual(self.post("powers", "juniper", wake=True)[1]["error"], "owner_says_no")
        self.assertEqual([(row["id"], row["write"], row["wake"]) for row in self.rows()],
                         [("juniper", False, False), ("scout", False, False)])


class WhoTests(AllowCase):
    def test_only_a_signed_in_page_changes_a_power(self):
        for name in ("rivet", "moss"):
            self.link(name)
        self.allow("moss")
        bodies = {"allow": {"agent": "rivet", **ALLOW}, "not-now": {"agent": "rivet"},
                  "powers": {"agent": "moss", "write": False}, "take-back": {"agent": "moss"}}
        before = self.rows()
        for word, body in bodies.items():
            path = f"/api/agents/{word}"
            with self.subTest(path=path):
                self.assertEqual(self.call(path, body, device="")[0], 401, "a signed-out page")
                self.assertEqual(self.call(path, body, device="x" * 43)[0], 401)
                self.assertEqual(self.call(path, body, origin="http://other.example.org")[0], 403)
                self.assertEqual(self.call(path, body, origin=None)[0], 403)
                with patch.object(Device, "allowed", return_value=False):
                    self.assertEqual(self.call(path, body)[0], 401, "revoked while it waited")
                self.assertEqual(self.rows(), before)
        self.assertEqual(self.call("/api/agents", device="")[0], 401)

    def test_two_devices_at_once_give_one_answer(self):
        self.link("rivet")
        second = self.settings.access.redeem(self.settings.access.issue())
        ready, answers = threading.Barrier(2), {}

        def press(device, handle):
            ready.wait(10)
            answers[handle] = self.call("/api/agents/allow", {"agent": "rivet", **ALLOW, "handle": handle}, device=device)

        threads = [threading.Thread(target=press, args=args) for args in ((self.device, "pebble"), (second, "juniper"))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(sorted(status for status, _ in answers.values()), [200, 409])
        first = next(answer for status, answer in answers.values() if status == 200)["agent"]
        late = next(answer for status, answer in answers.values() if status == 409)
        # The device that was late sees the row of the first one.
        self.assertEqual((late["error"], late["agent"], self.row("rivet")), ("answered", first, first))


class ListTests(AllowCase):
    def test_the_list_has_each_field_and_its_order(self):
        start = int(self.now[0])
        self.link("rivet")
        self.assertEqual(self.rows(), [{
            "id": "rivet", "label": "Rivet", "program": "claude", "folder": "~/work/rivet", "handle": "rivet",
            "state": "asks", "running": True, "can_write": True, "can_wake": True, "why": None, "write": False,
            "wake": False, "since": start}])
        self.now[0] += 5
        self.link("kite")
        self.allow("kite")
        # Moss suggests a handle that another agent has, and the label of Juniper falls back to its registration ID.
        self.link("moss", handle="kite")
        self.link("juniper", handle=None, label="!!!")
        # Scout runs in a plain terminal, and Pebble never asked.
        self.link("scout", send=False, asks={"program": "agy", "folder": "~", "wake": False})
        self.link("pebble", asks=None)
        self.rows()
        self.now[0] += 5
        self.assertEqual(self.tap("not-now", "scout")[0], 200)
        rows = {row["id"]: row for row in self.rows()}
        # Those that ask first, the oldest first; then the others by label. A link that never asked is not here.
        self.assertEqual(list(rows), ["rivet", "juniper", "moss", "kite", "scout"])
        self.assertEqual({name: (row["handle"], row["state"], row["since"]) for name, row in rows.items()}, {
            "rivet": ("rivet", "asks", start), "juniper": ("juniper", "asks", start + 5), "moss": ("kite2", "asks", start + 5),
            "kite": ("kite", "allowed", start + 5), "scout": ("scout", "not_now", start + 10)})
        self.assertEqual({key: rows["scout"][key] for key in ("program", "folder", "can_write", "can_wake", "why", "write", "wake")},
                         {"program": "agy", "folder": "~", "can_write": False, "can_wake": False, "why": "no_terminal",
                          "write": False, "wake": False})
        self.assertEqual((rows["kite"]["write"], rows["kite"]["wake"], rows["kite"]["why"]), (True, True, None))

        self.assertEqual(self.tap("allow", "moss", handle="kite2", write=False, wake=False)[0], 200)
        self.link("spruce", handle=None, label="Ki-te")
        self.assertEqual(self.row("spruce")["handle"], "kite3")

    def test_a_process_that_ended_leaves_the_row_and_says_so(self):
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   **({"user": OWNER} if ROOT else {}))
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        ticks = None
        while ticks is None:
            ticks = process_start(process.pid)
        self.link("rivet", owner_process={"pid": process.pid, "start_ticks": ticks})
        self.assertEqual((self.row("rivet")["running"], self.row("rivet")["state"]), (True, "asks"))
        process.kill()
        process.wait()
        self.assertEqual((self.row("rivet")["running"], self.row("rivet")["state"]), (False, "asks"))


if __name__ == "__main__":
    unittest.main()
