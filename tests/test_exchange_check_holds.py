"""Two sites while the secret check of one of them cannot run: its chat lines and its list of people wait, and
nothing else stops."""

import contextlib
import io
import json
import secrets
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import test_exchange_join as join
from parlor_room.exchange import api, api_settings, outbox, records
from parlor_room.room import members, store
from parlor_room.room.pipeline import Message


EARLIER = "A line from before."
LINES = ["An ordinary line.", "A second ordinary line."]
OF_SOUTH = "A line of South."


class CheckHoldsTests(join.JoinTests):
    test_two_sites_pair_talk_ask_change_keys_and_cut = None

    def setUp(self):
        """Each row of the table opens an independent pair."""

    @contextlib.contextmanager
    def isolated_sites(self):
        try:
            super().setUp()
            yield
        finally:
            self.doCleanups()

    def give_files(self, count):
        """New secret files in the folder of North, before its start; return the folder and the value of the last."""
        site = self.sites["north"]
        folder, paths = Path(site.room.exchange.pair_file).parent, []
        for place in range(1, count + 1):
            value = secrets.token_hex(16)
            paths.append(folder / f"kept-{place}.txt")
            paths[-1].write_text(value + "\n")
        site.room = replace(site.room, exchange=replace(site.room.exchange, secret_files=tuple(map(str, paths))))
        site.settings.rooms = (site.room,)
        store.configure(tuple(site.room for site in self.sites.values()))
        return folder, value

    def pair(self):
        self.start()
        self.invite()
        self.accept()
        self.settle()
        for name in join.SITES:
            self.confirm(name)
            self.settle()
        self.admitted()
        self.settle()

    def append(self, name, text, account=None):
        site = self.sites[name]
        with store.transaction(site.room.id) as tx:
            return store.append(tx, Message(account or site.account, "operator", secrets.token_hex(16), text,
                                            standing="shared")).seq

    def bodies(self, name):
        return [row["body"] for row in self.messages(name)]

    def crossed_lines(self):
        """The lines of North that South holds, in the order of South."""
        return [body for body in self.bodies("south") if body in LINES]

    def settled(self):
        """What North decided about its lines: the numbered ones, the ones that stay, and how far it came."""
        return (self.rows("north", "SELECT seq FROM exchange_outbox WHERE seq IS NOT NULL ORDER BY seq"),
                self.rows("north", "SELECT seq FROM exchange_unsent"),
                self.rows("north", "SELECT value FROM exchange_cursor WHERE key = 'exported_through'"))

    def test_lines_wait_for_the_check_and_nothing_else_stops(self):
        def file(place, of):
            return {"state": "waiting", "why": "secret_files", "file": place, "of": of}

        # (what is missing in the folder of North, how many secret files it has, the entry of each line that waits)
        for missing, count, entry in (
                (None, 1, None),
                ("kept-1.txt", 1, file(1, 1)),
                ("kept-2.txt", 2, file(2, 2)),
                ("access.json", 1, {"state": "waiting", "why": "access"})):
            with self.subTest(missing=missing), self.isolated_sites():
                self.check(missing, count, entry)

    def test_a_line_of_a_new_writer_waits_when_the_record_goes_away_after_the_check(self):
        with self.isolated_sites():
            self.pair()
            site = self.sites["north"]
            # The agent takes the name of the operator, so the new list is refused and the new writer is not on it.
            with store.transaction(site.room.id) as tx:
                members.set_profile(tx, site.agent, site.room.exchange.operator_name, None, None)
            access = site.settings.access
            access.change(lambda record: record["accounts"].append({"label": "Pebble", "role": "operator"}))
            writer = access.read()["accounts"][-1]["id"]
            before = self.settled()
            waiting = self.append("north", LINES[0], writer)
            export, away, missed = outbox.export, access.path.with_name("away"), []

            def without_record(tx, pairing, check):
                """The export with the check that was made already, while the access record is away."""
                if tx.room.id != site.room.id:
                    return export(tx, pairing, check)
                missed.append(pairing["pair"])
                access.path.rename(away)
                try:
                    return export(tx, pairing, check)
                finally:
                    away.rename(access.path)

            with patch.object(outbox, "export", without_record):
                self.settle()
            self.assertTrue(missed)
            self.assertEqual(self.settled(), before)
            self.assertEqual(self.page("north")["exchange"]["outbound"][str(waiting)],
                             {"state": "waiting", "why": "access"})

            # The record stays away for a whole pass, and the page is read before it comes back.
            access.path.rename(away)
            try:
                self.settle()
                self.assertEqual(self.settled(), before)
                self.assertEqual(self.page("north")["exchange"]["outbound"][str(waiting)],
                                 {"state": "waiting", "why": "access"})
            finally:
                away.rename(access.path)

            self.settle()
            self.assertEqual(self.settled()[0], before[0])
            self.assertEqual(self.rows("north", "SELECT why, name FROM exchange_unsent WHERE seq = ?", waiting),
                             [{"why": records.NOT_CONFIRMED, "name": site.room.exchange.operator_name}])

    def check(self, missing, count, entry):
        folder, value = self.give_files(count)
        self.pair()
        earlier = self.append("north", EARLIER)
        self.settle()
        self.assertIn(EARLIER, self.bodies("south"))
        settings = self.call("north", api_settings.read_route)
        answer = self.call("north", api_settings.write_route, change={"keep_external_days": 1},
                           revision=settings.data["revision"])
        self.assertEqual(answer.code, 200, answer.data)
        before = self.settled()

        waiting = [self.append("north", text) for text in LINES]
        private = self.append("north", f"Look: {value} is it.")
        away = folder / "away"
        if missing:
            (folder / missing).rename(away)
        site = self.sites["north"]
        with store.transaction(site.room.id) as tx:
            members.set_profile(tx, site.agent, "Scout", None, None)
        of_south = self.append("south", OF_SOUTH)
        answer = self.call("north", api.delete, role="operator", seq=earlier)
        self.assertEqual((answer.code, answer.data), (200, {"removed": True, "partner": "asked"}))
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.settle()
            self.settle()

        # The line of the partner comes in, and the receipt and the removal go out.
        self.assertIn(OF_SOUTH, self.bodies("north"))
        self.assertEqual(self.page("south")["exchange"]["outbound"][str(of_south)], {"state": "taken"})
        self.assertNotIn(EARLIER, self.bodies("south"))
        # The list of people waits for the check too: its last statement stays, and nobody is withdrawn.
        self.assertEqual([(row["name"], row["active"]) for row in self.members("south")["outside"]
                          if row["role"] == "agent"],
                         [("Rivet" if missing else "Scout", True)])
        # The daily part runs too: the text of the partner that is older than the days North keeps leaves its room.
        self.ahead += records.RECEIPT_DAILY_SECONDS
        self.settle()
        self.assertNotIn(OF_SOUTH, self.bodies("north"))

        if missing:
            self.assertEqual(self.crossed_lines(), [])
            for moment in ("in a pass", "after a restart"):
                with self.subTest(moment):
                    if moment == "after a restart":
                        self.servers.close()
                        self.start()
                    self.assertEqual(self.settled(), before)
                    page = self.page("north")
                    self.assertEqual({seq: shown for seq, shown in page["exchange"]["outbound"].items()
                                      if shown["state"] == "waiting"},
                                     {str(seq): entry for seq in (*waiting, private)})
                    for part in (str(folder), folder.parent.name, missing):
                        self.assertNotIn(part, json.dumps(page))
                        self.assertNotIn(part, log.getvalue())
            # Many passes, and one record of the reason.
            self.assertEqual([row["result"] for row in map(json.loads, log.getvalue().splitlines())
                              if row["action"] == records.AUDIT_CARRIER and row["result"] == entry["why"]],
                             [entry["why"]])
            away.rename(folder / missing)
            self.settle()

        self.assertEqual(self.crossed_lines(), LINES)
        self.assertEqual([row["name"] for row in self.members("south")["outside"] if row["role"] == "agent"], ["Scout"])
        outbound = self.page("north")["exchange"]["outbound"]
        self.assertEqual([outbound[str(seq)] for seq in waiting], [{"state": "taken"}] * len(LINES))
        # The check that ran late still keeps what it looks for.
        self.assertEqual(outbound[str(private)], {"state": "not_sent", "why": "secret"})
        self.assertFalse(any(value in body for body in self.bodies("south")))
