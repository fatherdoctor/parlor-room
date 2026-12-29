"""Pair two sites with different numbers of agents and writing accounts."""

import secrets
from dataclasses import replace
from unittest.mock import patch

import test_exchange_join
from parlor_room import access_parts
from parlor_room.exchange import records, running


class PeopleLimitTests(test_exchange_join.JoinTests):
    test_two_sites_pair_talk_ask_change_keys_and_cut = None

    def make_people(self, agents, accounts):
        site = self.sites["north"]
        access = site.settings.access
        # Exercise the roster boundary even when the access file normally holds fewer accounts.
        self.enterContext(patch.object(access_parts, "MAX_ACCOUNTS", max(accounts, access_parts.MAX_ACCOUNTS)))
        with access.locked():
            record = access.read()
            account = record["accounts"][0]
            for index in range(1, accounts):
                value = secrets.token_hex(len(account["id"]) // 2)
                record["accounts"].append({**account, "id": value, "label": f"Moss {index}"})
            access.write(record)

        first = site.room.members[0]
        extra = tuple(
            replace(first, member_id=f"scout-{index}", handle=f"scout-{index}",
                    label=f"Scout {index}", token_sha256=secrets.token_hex(32), profile=None)
            for index in range(1, agents)
        )
        site.room = replace(site.room, members=(first, *extra))
        site.settings.rooms = (site.room,)

    def test_people_stated_by_one_site(self):
        cases = (
            (5, 3, None, 8),
            (6, 3, None, 9),
            (1, 31, None, 32),
            (2, 31, "no_free_place", 0),
            (records.ROOM_MEMBERS, 1, "no_free_place", 0),
        )
        for index, (agents, accounts, refused, stated) in enumerate(cases):
            with self.subTest(agents=agents, accounts=accounts):
                if index:
                    super().setUp()
                try:
                    self.make_people(agents, accounts)
                    self.start()
                    self.invite()
                    self.accept()
                    self.settle()
                    for name in ("north", "south"):
                        self.confirm(name)
                        self.settle()

                    site = self.sites["north"]
                    self.assertEqual(running.get(site.room.id).refused, refused)
                    self.assertEqual(len(self.members("north")["local"]), stated)
                    self.assertEqual(len(self.members("south")["outside"]), stated)
                finally:
                    self.doCleanups()
