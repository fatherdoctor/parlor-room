"""Move chats through the settings route and read the resulting list on either device."""

from copy import copy
from types import SimpleNamespace
from unittest.mock import patch

from parlor_room import sessions_api, settings_api
from test_logout import ServedCase, UNAUTHORIZED


class OrderTests(ServedCase):
    def test_moves_and_changes_to_the_list(self):
        rows = self.settings.static_sessions
        sample = rows.pop("demo")
        for id in ("rivet", "moss", "kite", "scout"):
            row = copy(sample)
            row.id, row.label = id, id.title()
            rows[id] = row
        scout = rows.pop("scout")
        rooms = [SimpleNamespace(id=id, label=id.title(), form=form, kind="local")
                 for id, form in (("juniper", "group"), ("pebble", "direct"))]
        self.enterContext(patch.object(settings_api, "open_rooms", return_value=rooms))
        self.enterContext(patch.object(sessions_api, "open_rooms", return_value=rooms))
        self.enterContext(patch.object(settings_api, "icons", return_value=None))
        path = settings_api.beside(self.access, "order")

        def move(chat, before, device):
            return self.call("POST", "/api/settings/order", device, data={"chat": chat, "before": before})

        base = "rivet moss kite juniper pebble"
        cases = [
            ("no file", None, None, base),
            ("damaged file", lambda: path.write_text("{"), None, base),
            ("up", ("kite", "moss", self.token), 200, "rivet kite moss pebble juniper"),
            ("down from another device", ("rivet", "moss", self.other), 200, "kite rivet moss pebble juniper"),
            ("end", ("kite", None, self.token), 200, "rivet moss pebble kite juniper"),
            ("unknown chat", ("scout", "kite", self.token), (404, "unknown_chat"), "rivet moss pebble kite juniper"),
            ("unknown target", ("kite", "scout", self.token), (404, "unknown_chat"), "rivet moss pebble kite juniper"),
            ("same chat", ("kite", "kite", self.token), (422, "invalid_order"), "rivet moss pebble kite juniper"),
            ("other group", ("kite", "juniper", self.token), (422, "invalid_order"), "rivet moss pebble kite juniper"),
            ("new chat", lambda: rows.update(scout=scout), None, "rivet moss pebble kite scout juniper"),
            ("move after joining", ("kite", "moss", self.token), 200, "rivet kite moss pebble scout juniper"),
            ("away", lambda: rows.pop("moss"), None, "rivet kite pebble scout juniper"),
            ("move while away", ("scout", "kite", self.other), 200, "rivet scout kite pebble juniper"),
            ("back", lambda: rows.update(moss=sample_moss), None, "rivet scout kite moss pebble juniper"),
        ]
        sample_moss = rows["moss"]
        self.assertEqual(move("kite", None, None), UNAUTHORIZED)
        for name, action, expected, shown in cases:
            with self.subTest(name=name):
                if callable(action):
                    action()
                if isinstance(action, tuple):
                    code, answer = move(*action)
                    if expected == 200:
                        self.assertEqual(code, 200)
                        self.assertEqual([id for id in answer["order"] if id in shown.split()], shown.split())
                    else:
                        self.assertEqual((code, answer["error"]), expected)
                for device in (self.token, self.other):
                    code, answer = self.call("GET", "/api/sessions", device)
                    self.assertEqual(code, 200)
                    self.assertEqual([row["id"] for row in answer["sessions"]], shown.split())

        extras = {}
        for index in range(201):
            row = copy(sample)
            row.id = f"moss-{index}"
            row.label = "Moss"
            extras[row.id] = row
        rows.update(extras)
        for chat in ("moss-0", "moss-1"):
            self.assertEqual(move(chat, "kite", self.token)[0], 200)
        rows.pop("moss-0")
        self.assertEqual(self.call("GET", "/api/sessions", self.other)[0], 200)
        for chat in extras:
            rows.pop(chat, None)
        self.assertEqual(self.call("GET", "/api/sessions", self.other)[0], 200)
        rows.update({chat: extras[chat] for chat in ("moss-0", "moss-1")})
        code, answer = self.call("GET", "/api/sessions", self.other)
        self.assertEqual(code, 200)
        shown = [row["id"] for row in answer["sessions"]]
        self.assertEqual(shown, "rivet scout moss-1 kite moss pebble moss-0 juniper".split())
