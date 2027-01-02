"""`/api/rooms` over a real server with the real start of the rooms: who may use it, each refusal, and a room that is made,
used and deleted with no restart.

The agents are linked by a stand-in, and no wake endpoint answers. All names are invented.
"""

import http.client
import json
import threading
import time
import unittest
from unittest.mock import patch

from parlor_room import audit, server
from parlor_room.access import COOKIE
from parlor_room.room import catalog, endpoint, members, service, store, wake
from parlor_room.room.endpoint import Answer
from parlor_room.routes import Device
from test_room_catalog import NAMES, RoomsCase, row_of

ORIGIN = "http://parlor-room.test"


class RoutesCase(RoomsCase):
    def setUp(self):
        self.asks = []
        super().setUp()
        self.enterContext(patch.object(audit, "_STRICT_FIELDS", True))
        self.enterContext(patch.object(server, "STREAM_POLL_SECONDS", 0.01))
        self.enterContext(patch.object(endpoint, "ask", self.endpoint))
        # The base class keeps the wakes still. Here their threads run.
        self.enterContext(patch.object(wake, "consider", lambda room_id, seq: wake.Controller.signal(room_id)))
        self.enterContext(service.running(self.settings))
        self.rooms = catalog.Catalog.current
        self.token = self.settings.access.redeem(self.settings.access.issue())
        self.server = server.Server(self.settings)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def endpoint(self, socket_path, owner_uid, word, request_id, cause=None, wake_id=None):
        self.asks.append(socket_path)
        return Answer("accepted", written=True)

    def open_answer(self, method, path, body=None, token=None, origin=ORIGIN):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        headers = {"Host": "parlor-room.test", "Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        if token != "":
            headers["Cookie"] = f"{COOKIE}={token or self.token}"
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        answer = connection.getresponse()
        self.addCleanup(answer.close)
        return answer

    def call(self, path, body=None, **fields):
        answer = self.open_answer("GET" if body is None else "POST", path, body, **fields)
        data = answer.read()
        return answer.status, json.loads(data) if data else None

    def made(self, label="Garden", agents=("rivet",)):
        status, room = self.call("/api/rooms", {"label": label, "agents": list(agents)})
        self.assertEqual(status, 201, room)
        return room

    def records(self):
        return [{key: value for key, value in json.loads(line).items() if key != "time"}
                for line in self.log.getvalue().splitlines() if line.startswith("{")]

    def until(self, check, what):
        deadline = time.monotonic() + 10
        while not check():
            if time.monotonic() > deadline:
                self.fail(what)
            time.sleep(0.01)


class AccessTests(RoutesCase):
    def test_nobody_but_a_signed_in_owner_changes_the_catalog(self):
        room = self.made()
        rows = self.rooms.rows
        changes = {"/api/rooms": {"label": "Orchard", "agents": ["rivet"]},
                   "/api/rooms/rename": {"room": room["id"], "revision": 1, "label": "Orchard"},
                   "/api/rooms/delete": {"room": room["id"], "revision": 1, "remove_messages": True},
                   "/api/room/add": {"room": room["id"], "member": "moss"}}
        for path, body in changes.items():
            with self.subTest(path=path):
                self.assertEqual(self.call(path, body, token="")[0], 401)
                self.assertEqual(self.call(path, body, token="x" * 43)[0], 401)
                self.assertEqual(self.call(path, body, origin="http://other.example.org")[0], 403)
                self.assertEqual(self.call(path, body, origin=None)[0], 403)
                with patch.object(Device, "allowed", return_value=False):
                    self.assertEqual(self.call(path, body)[0], 401, "revoked while it waited")
                self.assertEqual(self.rooms.rows, rows)
        self.assertEqual(self.call("/api/rooms", token="")[0], 401)
        self.assertEqual(self.files().count(f"rooms/{room['id']}.sqlite"), 1)


class RefusalTests(RoutesCase):
    def test_each_refusal_has_its_word_and_changes_nothing(self):
        room, other = self.made(), self.made("Orchard", NAMES[1:9])
        new = {"label": "Meadow", "agents": ["rivet"]}
        rename = {"room": room["id"], "revision": 1, "label": "Meadow"}
        delete = {"room": room["id"], "revision": 1}
        cases = [
            ("/api/rooms", {**new, "label": ""}, 422, {"error": "invalid_label"}),
            ("/api/rooms", {**new, "label": "x" * 61}, 422, {"error": "invalid_label"}),
            ("/api/rooms", {**new, "label": "garden"}, 409, {"error": "label_taken"}),
            ("/api/rooms", {**new, "agents": []}, 422, {"error": "invalid_agents"}),
            ("/api/rooms", {"label": "Meadow"}, 422, {"error": "invalid_agents"}),
            ("/api/rooms", {**new, "agents": list(NAMES)}, 409, {"error": "limit", "limit": "agents", "most": 8}),
            ("/api/rooms", {**new, "agents": ["nobody"]}, 409, {"error": "not_linked", "agent": "nobody"}),
            ("/api/rooms/rename", {**rename, "revision": 2}, 409, {"error": "stale"}),
            ("/api/rooms/rename", {**rename, "revision": "1"}, 422, {"error": "invalid_revision"}),
            ("/api/rooms/rename", {**rename, "label": "Orchard"}, 409, {"error": "label_taken"}),
            ("/api/rooms/rename", {**rename, "label": " "}, 422, {"error": "invalid_label"}),
            ("/api/rooms/rename", {**rename, "room": "r-00000000"}, 404, {"error": "unknown_room"}),
            ("/api/rooms/delete", {**delete, "revision": 0}, 409, {"error": "stale"}),
            ("/api/rooms/delete", {"room": room["id"]}, 422, {"error": "invalid_revision"}),
            *(("/api/rooms/delete", {**delete, "remove_messages": word}, 422, {"error": "invalid_setting"})
              for word in (1, 0, "true", None, [])),
            ("/api/room/add", {"room": other["id"], "member": "rivet"}, 409, {"error": "limit", "limit": "agents"}),
            ("/api/room/add", {"room": room["id"], "member": "nobody"}, 404, {"error": "unknown_member"})]
        rows, before = self.rooms.rows, self.files()
        for path, body, status, words in cases:
            with self.subTest(path=path, body=body):
                found, answer = self.call(path, body)
                self.assertEqual((found, {key: answer.get(key) for key in words}), (status, words))
                self.assertEqual((self.rooms.rows, self.files()), (rows, before))
        self.assertNotIn("nobody", self.log.getvalue())
        self.assertNotIn("Meadow", self.log.getvalue())

    def test_a_session_without_a_link_is_named(self):
        never, before = self.made(), self.made("Orchard", ["rivet", "moss"])
        self.assertEqual(self.call("/api/room/remove", {"room": before["id"], "member": "moss"})[0], 200)
        del self.links["moss"]
        for room in (never, before):
            with self.subTest(room=room["label"]):
                self.assertEqual(self.call("/api/room/add", {"room": room["id"], "member": "moss"}),
                                 (409, {"error": "not_linked", "agent": "moss", "retry_after": None}))

    def test_a_ninth_room(self):
        for number in range(8):
            self.made(f"Room {number}", [NAMES[number]])
        status, answer = self.call("/api/rooms", {"label": "Room 8", "agents": ["rivet"]})
        self.assertEqual((status, answer["error"], answer["limit"], answer["most"]), (409, "limit", "rooms", 8))

    def test_a_catalog_that_cannot_be_used_says_why(self):
        self.rooms.trouble = "Repair it."
        for path, body in (("/api/rooms", None), ("/api/rooms", {"label": "Garden", "agents": ["rivet"]})):
            self.assertEqual(self.call(path, body), (503, {"error": "rooms_off", "line": "Repair it.", "retry_after": None}))
        catalog.Catalog.current = None
        self.assertEqual(self.call("/api/rooms")[0], 404, "a host without rooms answers as an older version")


class LifeTests(RoutesCase):
    blocks = (("desk", [row_of("rivet"), row_of("kite")]),)

    def test_the_list_of_the_rooms_and_the_sessions(self):
        del self.links["pebble"]
        room = self.made(agents=["rivet", "moss"])
        status, answer = self.call("/api/rooms")
        self.assertIs(answer["takes_agents"], True)
        with patch.object(members.Listener, "serving", {}):
            self.assertIs(self.call("/api/rooms")[1]["takes_agents"], False)
        self.assertEqual((status, answer["rooms"]), (200, [
            {"id": "desk", "label": "Desk", "revision": 1, "agents": ["rivet", "kite"]},
            {"id": room["id"], "label": "Garden", "revision": 1, "agents": ["rivet", "moss"]}]))
        sessions = {row["id"]: row for row in answer["sessions"]}
        self.assertEqual(sessions["rivet"], {"id": "rivet", "label": "Rivet", "provider": "claude", "handle": "rivet",
                                             "state": "ready", "line": None, "list_name": "Rivet",
                                             "profile": {"name": None, "look": None, "face": None}})
        # Both names and the real face: the picker shows the list name beside the profile of the agent.
        self.assertEqual((sessions["pebble"]["list_name"], sessions["pebble"]["profile"]),
                         ("Pebble", {"name": None, "look": None, "face": None}))
        self.assertEqual((sessions["pebble"]["handle"], sessions["pebble"]["state"]), (None, "not_linked"))
        # The list holds eligible agents and ones without room access: the line of the last is a plain sentence, and the
        # page links it to the guide (tests/test_rooms_page.js).
        self.assertEqual(sessions["pebble"]["line"], "Room access is off for this agent.")

    def test_the_list_shows_both_names_and_the_real_face(self):
        # An agent in no room keeps its site-wide chat name in the chat choices, under `room_name`.
        body = {"chat": "pebble", "name": "Pebble desk", "room_name": "Pee", "look": None, "face": None}
        self.assertEqual(self.call("/api/settings/chat", body)[0], 200)
        sessions = {row["id"]: row for row in self.call("/api/rooms")[1]["sessions"]}
        self.assertEqual((sessions["pebble"]["list_name"], sessions["pebble"]["profile"]),
                         ("Pebble desk", {"name": "Pee", "look": None, "face": None}))
        # With the catalog profile gone, the chat choice alone still answers the profile.
        self.rooms.profiles.pop("pebble")
        sessions = {row["id"]: row for row in self.call("/api/rooms")[1]["sessions"]}
        self.assertEqual(sessions["pebble"]["profile"], {"name": "Pee", "look": None, "face": None})

    def test_an_icon_only_edit_keeps_the_catalog_name(self):
        # An agent in no open room: the catalog keeps its one profile. An edit without `room_name` changes the
        # icon alone, so the catalog keeps the name it has.
        body = {"chat": "pebble", "name": None, "room_name": "Pee", "look": None, "face": None}
        self.assertEqual(self.call("/api/settings/chat", body)[0], 200)
        del body["room_name"]
        self.assertEqual(self.call("/api/settings/chat", {**body, "face": "owl"})[0], 200)
        sessions = {row["id"]: row for row in self.call("/api/rooms")[1]["sessions"]}
        self.assertEqual(sessions["pebble"]["profile"], {"name": "Pee", "look": None, "face": "owl"})

    def test_clearing_the_name_in_a_room_drops_the_saved_room_name(self):
        body = {"chat": "moss", "name": None, "room_name": "Harbor", "look": None, "face": None}
        self.assertEqual(self.call("/api/settings/chat", body)[0], 200)
        listed = {row["id"]: row for row in self.call("/api/sessions")[1]["sessions"]}
        self.assertEqual(listed["moss"]["given"], {"room_name": "Harbor"})
        self.assertEqual(self.call("/api/room/add", {"room": "desk", "member": "moss"})[0], 200)
        cleared = {"room": "desk", "member": "moss", "name": None, "look": None, "face": None}
        self.assertEqual(self.call("/api/room/profile", cleared)[0], 200)
        listed = {row["id"]: row for row in self.call("/api/sessions")[1]["sessions"]}
        self.assertNotIn("given", listed["moss"])
        sessions = {row["id"]: row for row in self.call("/api/rooms")[1]["sessions"]}
        self.assertEqual(sessions["moss"]["profile"], {"name": None, "look": None, "face": None})

    def test_a_room_is_made_used_and_deleted_and_the_others_go_on(self):
        room = self.made()
        self.assertRegex(room["id"], r"\Ar-[0-9a-f]{8}\Z")
        self.assertEqual({**room, "id": None}, {"id": None, "label": "Garden", "revision": 1, "agents": ["rivet"]})
        listed = {row["id"]: row for row in self.call("/api/sessions")[1]["sessions"]}
        self.assertEqual(listed[room["id"]], {"id": room["id"], "label": "Garden", "kind": "room", "form": "group",
                                              "room_kind": "local",
                                              "members": [{"id": "rivet", "session": "rivet", "name": None,
                                                           "look": None, "face": None}]})
        # One agent: the message names nobody and asks it, and its wake goes out.
        send = {"room": room["id"], "text": "How is the soil?", "client_msg_id": "a" * 32}
        self.assertEqual(self.call("/api/room/send", send)[0], 200)
        self.until(lambda: self.asks == ["/nonexistent/rivet.sock"], "no wake of a room that was made on the page")
        self.assertEqual(self.asked(room["id"]), ["rivet"])

        stream = self.open_answer("GET", f"/api/room/events?room={room['id']}")
        self.assertEqual(stream.status, 200)
        while not (line := stream.readline()).startswith(b"data: "):
            pass
        self.assertIs(json.loads(line[6:])["room"]["needs_mention"], False)
        added = self.call("/api/room/add", {"room": room["id"], "member": "moss"})
        self.assertEqual(added, (200, {"in_room": True, "open_asks": 1, "needs_mention": True}))
        while not (line.startswith(b"data: ") and json.loads(line[6:]).get("room", {}).get("needs_mention")):
            line = stream.readline()

        revision = self.call("/api/rooms")[1]["rooms"][1]["revision"]
        renamed = self.call("/api/rooms/rename", {"room": room["id"], "revision": revision, "label": "Orchard"})
        self.assertEqual((renamed[0], renamed[1]["label"], renamed[1]["revision"]), (200, "Orchard", revision + 1))
        answer = self.open_answer("POST", "/api/rooms/delete", {"room": room["id"], "revision": revision + 1})
        self.assertEqual((answer.status, answer.read(), answer.getheader("Content-Length")), (204, b"", None))
        # The stream ends by itself.
        while stream.readline():
            pass
        for path in (f"/api/room/events?room={room['id']}", f"/api/room/summary?room={room['id']}"):
            self.assertEqual(self.call(path), (410, {"error": "room_deleted", "retry_after": None}))
        self.assertEqual(self.call("/api/room/send", {**send, "client_msg_id": "b" * 32})[0], 410)
        self.assertEqual(self.call("/api/rooms/delete", {"room": room["id"], "revision": revision + 2})[0], 404)
        self.assertEqual([row["id"] for row in self.call("/api/rooms")[1]["rooms"]], ["desk"])
        self.assertEqual(self.call("/api/room/send", {**send, "room": "desk", "text": "@kite hello"})[0], 200)
        self.assertEqual(self.asked("desk"), ["kite"])

        records = [record for record in self.records() if record["action"].startswith("room_") and "room_id" in record]
        self.assertEqual([(record["action"], record["result"]) for record in records if record["room_id"] == room["id"]], [
            ("room_create", "accepted"), ("room_send", "accepted"), ("room_add", "accepted"), ("room_rename", "accepted"),
            ("room_delete", "accepted")])

    def test_a_deletion_with_the_messages_says_so_in_its_record(self):
        room = self.made()
        self.assertEqual(self.call("/api/rooms/delete", {"room": room["id"], "revision": 1, "remove_messages": True}), (204, None))
        record = self.records()[-1]
        self.assertEqual((record["action"], record["result"], record["room_id"], record.get("code")),
                         ("room_delete", "accepted", room["id"], "messages_removed"))
        self.assertEqual([name for name in self.files() if room["id"] in name], [])

    def test_files_that_cannot_move_are_told_and_the_room_is_closed(self):
        room = self.made()
        with patch.object(catalog.Files, "aside", side_effect=OSError("no space")):
            status, answer = self.call("/api/rooms/delete", {"room": room["id"], "revision": 1, "remove_messages": True})
        self.assertEqual((status, answer["files_pending"], self.records()[-1]["result"]), (200, True, "accepted"))
        self.assertIn("could not be erased", answer["line"])
        self.assertEqual(self.call(f"/api/room/summary?room={room['id']}")[0], 410)
        self.assertNotIn("messages_removed", self.log.getvalue())

    def test_the_wakes_of_a_deleted_room_end_and_a_late_signal_starts_none(self):
        room = self.made()
        controller = wake.Controller.rooms[room["id"]]
        self.assertTrue(controller.thread.is_alive())
        self.call("/api/rooms/delete", {"room": room["id"], "revision": 1})
        self.assertFalse(controller.thread.is_alive())
        for _ in range(2):
            wake.Controller.signal(room["id"])
        self.assertIs(wake.Controller.rooms[room["id"]], controller)
        self.assertFalse(controller.thread.is_alive())
        self.assertTrue(wake.Controller.rooms["desk"].thread.is_alive())

    def test_many_devices_at_once_make_eight_rooms_and_no_more(self):
        answers = []

        def make(number):
            answers.append(self.call("/api/rooms", {"label": f"Room {number}", "agents": [NAMES[number % 9]]})[0])

        threads = [threading.Thread(target=make, args=(number,)) for number in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(answers), [201] * 7 + [409] * 3)
        paths = [database.room.database for database in store.Database.configured.values()]
        self.assertEqual(len(set(paths)), 8)


del RoomsCase


if __name__ == "__main__":
    unittest.main()
