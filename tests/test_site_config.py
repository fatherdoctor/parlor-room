import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from exchange_fakes import FakeSite

from parlor_room import exchange, site_config
from parlor_room.sessions import Settings
from parlor_room.site_config import DEFAULT_SITE, SCHEMA_VERSION, load_site_config, upgrade

ROOT = Path(__file__).resolve().parent.parent


def legacy_config():
    """A configuration as written before the schema stamp, with invented sessions and grants."""
    return {"bind": "127.0.0.1", "port": 0, "hosts": ["parlor-room.test"], "clients": ["127.0.0.1/32"],
            "access_file": "/nonexistent/access.json",
            "sessions": [{"id": "claude-one", "label": "First helper", "provider": "claude",
                          "transcript": "/nonexistent/one.jsonl", "send": True, "input_socket": "/nonexistent/in",
                          "input_uid": 4242},
                         {"id": "claude-two", "label": "Second helper", "provider": "claude",
                          "transcript": "/nonexistent/two.jsonl"}]}


class UpgradeTests(unittest.TestCase):
    def test_legacy_config_gains_stamp_and_defaults_and_keeps_sessions(self):
        original = legacy_config()
        upgraded = upgrade(original)
        self.assertEqual(upgraded["schema"], SCHEMA_VERSION)
        self.assertEqual(upgraded["site"], DEFAULT_SITE)
        self.assertEqual(upgraded["sessions"], legacy_config()["sessions"])
        self.assertEqual(original, legacy_config(), "the caller's copy must stay untouched")
        upgraded["site"]["display"]["theme"] = "dark"
        self.assertEqual(DEFAULT_SITE["display"]["theme"], "system", "the defaults must not be shared")

    def test_upgrade_is_idempotent(self):
        once = upgrade(legacy_config())
        self.assertEqual(upgrade(once), once)

    def test_current_config_keeps_its_site(self):
        config = dict(legacy_config(), schema=1, site={"name": "Lab", "time_zone": "UTC",
                                                       "display": {"text_size": "large"}})
        upgraded, site = load_site_config(config)
        self.assertEqual(upgraded["site"], config["site"])
        self.assertEqual(site.description(), {"name": "Lab", "timeZone": "UTC",
                                              "display": {"textSize": "large", "density": "comfortable",
                                                          "theme": "system"}})

    def test_refuses_newer_or_malformed_schema(self):
        for schema in (SCHEMA_VERSION + 1, -1, "1", 1.0, True, None):
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                upgrade(dict(legacy_config(), schema=schema))
        for config in ([], "{}", None):
            with self.subTest(config=config), self.assertRaises(ValueError):
                upgrade(config)

    def test_unstamped_site_block_is_refused(self):
        with self.assertRaises(ValueError):
            upgrade(dict(legacy_config(), site={"name": "Lab"}))


class SiteTests(unittest.TestCase):
    def load(self, site):
        return load_site_config(dict(legacy_config(), schema=1, site=site))[1]

    def test_missing_site_fields_take_defaults(self):
        self.assertEqual(self.load({}).description()["name"], DEFAULT_SITE["name"])
        self.assertEqual(load_site_config(dict(legacy_config(), schema=1))[1], self.load({}))

    def test_rejects_bad_site_values(self):
        bad = [
            {"name": ""}, {"name": " padded"}, {"name": "x" * 61}, {"name": "line\nbreak"}, {"name": 7},
            {"time_zone": "Mars/Olympus"}, {"time_zone": "../../etc/passwd"}, {"time_zone": "/etc/localtime"},
            {"time_zone": ""}, {"time_zone": 5},
            {"display": {"text_size": "huge"}}, {"display": {"theme": "neon"}}, {"display": {"density": None}},
            {"display": {"font": "serif"}}, {"display": []}, {"owner": "someone"}, [],
        ]
        for site in bad:
            with self.subTest(site=site), self.assertRaises(ValueError):
                self.load(site)

    def test_accepts_named_time_zone_when_data_exists(self):
        try:
            site = self.load({"time_zone": "America/Chicago"})
        except ValueError:
            self.skipTest("no time zone data on this host")
        self.assertEqual(site.time_zone, "America/Chicago")

    def test_accepts_http_and_https_links_in_order(self):
        links = [{"label": "Team handbook", "url": "https://handbook.example.com/"},
                 {"label": "Build status", "url": "http://builds.example.com:8080/status?branch=main#latest"},
                 {"label": "x" * 60, "url": "HTTPS://[::1]/"}]
        self.assertEqual(self.load({"links": links}).description()["links"], links)

    def test_empty_or_missing_links_are_left_out(self):
        for site in ({}, {"links": []}):
            with self.subTest(site=site):
                loaded = self.load(site)
                self.assertEqual(loaded.links, ())
                self.assertNotIn("links", loaded.description())

    def test_rejects_bad_link_urls(self):
        for url in ("javascript:alert(1)", "data:text/html,hello", "ftp://files.example.com/", "file:///etc/hosts",
                    "//example.com/", "/settings", "example.com", "", "https://", "https:example.com", "https://:80/",
                    " https://example.com/", "https://example.com/a b", "java\nscript:alert(1)",
                    "https://exam\tple.com/", "https://example.com\\@other.example.com/",
                    "https://user:x@example.com/", "https://user@example.com/", "https://example.com:port/",
                    "https://example.com:70000/", "https://[::1/", "https://example.com/" + "x" * 2048, None, 5, []):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.load({"links": [{"label": "Link", "url": url}]})

    def test_rejects_bad_link_labels_and_shapes(self):
        url = "https://example.com/"
        rows = [{"label": label, "url": url} for label in ("", " padded", "x" * 61, "line\nbreak", 7, None)]
        rows += [{"label": "Link"}, {"url": url}, {"label": "Link", "url": url, "icon": "star"}, url, None, []]
        for links in [*([row] for row in rows), [{"label": "Good", "url": url}, rows[0]],
                      None, {}, url, {"label": "Link", "url": url}]:
            with self.subTest(links=links), self.assertRaises(ValueError):
                self.load({"links": links})

    def test_example_configuration_loads_with_no_links(self):
        example = json.loads((ROOT / "example.config.json").read_text())
        self.assertEqual(example["site"]["links"], [])
        self.assertEqual(load_site_config(example)[1].links, ())

    def test_example_configuration_holds_the_room_of_the_guide(self):
        example = json.loads((ROOT / "example.config.json").read_text())
        load_site_config(example)
        self.assertEqual([(room["id"], [row["handle"] for row in room["members"]]) for room in example["rooms"]],
                         [("desk", ["claude-a", "codex-c", "planner-b"])])
        self.assertIn("wake_ledger", example)

    def test_the_configuration_page_lists_every_key_of_a_room(self):
        page = (ROOT / "docs" / "configuration.md").read_text()
        room = page[page.index("\n## The room\n"):]
        listed = set(re.findall(r"^\| `([a-z0-9_]+)` \|", room, re.MULTILINE))
        wanted = (site_config.ROOM_KEYS | site_config.ROOM_OPTIONAL_KEYS | site_config.MEMBER_KEYS
                  | site_config.RUNNER_KEYS | site_config.EXCHANGE_KEYS | site_config.EXCHANGE_OPTIONAL_KEYS
                  | {"room", "rooms", "wake_ledger"})
        self.assertEqual(wanted - listed, set())

    def test_the_page_gives_the_exchange_block_one_row_of_four_cells_per_key(self):
        """A row of more cells than its header loses its last one on the page, so the last column is not what it says.
        The table of the exchange block names every key of the block, the one optional key among them."""
        page = (ROOT / "docs" / "configuration.md").read_text()
        section = page[page.index("### The exchange block\n"):]
        table = section[section.index("| Key | Type | Rule | Example |"):]
        rows = [[cell.strip() for cell in row.strip("|").split("|")] for row in table.split("\n\n")[0].splitlines()]
        listed = {row[0].strip("`"): row for row in rows[2:]}
        self.assertEqual(sorted(listed), sorted(site_config.EXCHANGE_KEYS | site_config.EXCHANGE_OPTIONAL_KEYS))
        for name, row in listed.items():
            with self.subTest(key=name):
                self.assertEqual(len(row), len(rows[0]))


class SessionIdTests(unittest.TestCase):
    def config_with_ids(self, *ids):
        config = legacy_config()
        config["sessions"] = [dict(config["sessions"][1], id=value) for value in ids]
        return config

    def test_accepts_existing_style_ids(self):
        for value in ("demo", "claude-one", "Codex_2", "gemini.mc", "x" * 64):
            with self.subTest(value=value):
                load_site_config(self.config_with_ids(value))

    def test_rejects_unstable_ids(self):
        for value in ("", " demo", "demo ", "two\nlines", "tab\there", "x" * 65, 5, None, ["demo"]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                load_site_config(self.config_with_ids(value))

    def test_rejects_repeated_ids(self):
        with self.assertRaises(ValueError):
            load_site_config(self.config_with_ids("same", "same"))

    def test_rejects_malformed_session_list(self):
        for sessions in (None, {}, ["demo"]):
            with self.subTest(sessions=sessions), self.assertRaises(ValueError):
                load_site_config(dict(legacy_config(), sessions=sessions))


FAKE_SITE = FakeSite()
REMOTE = FAKE_SITE.repository
ACCESS = "/srv/invented/access"


def room_block(identifier="desk", **fields):
    return {"id": identifier, "label": "Desk", "database": f"/srv/invented/{identifier}.sqlite3",
            "member_socket": f"/run/invented/{identifier}.sock",
            "members": [{"session": "claude-one", "handle": "review", "token_sha256": "ab" * 32}], **fields}


def exchange_block(identifier="exchange", room=None, **fields):
    """A shared room; `fields` change its `exchange` block and `room` changes the room around it."""
    return room_block(identifier, **{"kind": "shared", "exchange": {
        "site_slug": FAKE_SITE.site_slug, "repository": REMOTE, "pair_file": f"{ACCESS}/{identifier}.pair.json",
        "carrier_socket": f"/run/invented/{identifier}-carrier.sock", "carrier_uid": 4250,
        "operator_name": "North desk", **fields}, **(room or {})})


class ExchangeRoomTests(unittest.TestCase):
    def load(self, *rooms, modules=("records",), **fields):
        """The rooms and the site of a configuration, in a version whose exchange has only these `modules`."""
        with patch.object(exchange, "MODULES", modules):
            upgraded, site = load_site_config(
                {**legacy_config(), "access_file": f"{ACCESS}/access.json", "rooms": list(rooms), **fields})
        return site_config.parse_rooms(upgraded), site

    def test_an_exchange_room_waits_until_every_module_is_built(self):
        unfinished = ("records", "not_there")
        with self.assertRaisesRegex(ValueError, "not_there"):
            self.load(room_block(), exchange_block(), modules=unfinished)
        self.assertEqual([room.id for room in self.load(room_block(), modules=unfinished)[0]], ["desk"])

    def test_an_exchange_room_stands_beside_the_local_group_room(self):
        # In both orders of the file the agents keep the socket of the local group room.
        for blocks in ([room_block(), exchange_block()], [exchange_block(), room_block()]):
            rooms, site = self.load(*blocks)
            with self.subTest(first=blocks[0]["id"]):
                self.assertEqual({room.id: room.kind for room in rooms}, {"desk": "local", "exchange": "shared"})
                found = {room.id: room.exchange for room in rooms}
                self.assertIsNone(found["desk"])
                # The record holds the one optional key of the block at its default, whether the file names it or not.
                self.assertEqual(vars(found["exchange"]), {**exchange_block()["exchange"], "secret_files": ()})
                self.assertEqual(site.agent_socket, room_block()["member_socket"])
        self.assertEqual(self.load(exchange_block())[1].agent_socket, exchange_block()["member_socket"])

    def test_values_at_the_limits_are_taken(self):
        for field, values in {
            "site_slug": ("ab", "a" * 20, "north-2"),
            "operator_name": ("N", "x" * 40, "North desk", "Operators", "Room 2"),
            "repository": (REMOTE, "https://git.example.org:8443/both/record", "ssh://git.example.org/both/record.git",
                           "ssh://git@git.example.org:2222/both/record.git", "git@git.example.org:both/record.git"),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    rooms, _ = self.load(exchange_block(**{field: value}))
                    self.assertEqual(getattr(rooms[0].exchange, field), value)

    def test_the_secret_files_of_the_exchange_block(self):
        """One table: what the optional key takes, and what it refuses. A refusal names no path of a file."""
        rooms, _ = self.load(exchange_block())
        self.assertEqual(rooms[0].exchange.secret_files, ())
        for given in ([], ["/srv/invented/one.txt"], ["/srv/invented/one.txt", "/srv/invented/two.json"]):
            with self.subTest(given=given):
                rooms, _ = self.load(exchange_block(secret_files=given))
                self.assertEqual(rooms[0].exchange.secret_files, tuple(given))
        value = "x" * 40
        for bad, reason in (("auth.txt", "list of texts"), (None, "list of texts"), (7, "list of texts"),
                            ([None], "list of texts"), ([7], "list of texts"), ([f"/srv/{value}\x00"], "list of texts"),
                            ([""], "must be absolute"), ([f"{value}/one"], "must be absolute"),
                            ([f"/srv/one\ntwo"], "must be absolute")):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, reason) as refused:
                    self.load(exchange_block(secret_files=bad))
                self.assertNotIn(value, str(refused.exception))

    def test_what_is_refused(self):
        checkout = ROOT / "exchange.pair.json"
        shared = exchange_block()
        without_uid = {key: value for key, value in shared["exchange"].items() if key != "carrier_uid"}
        outside = {**shared["members"][0], "site": "outside"}
        grant = {"uid": 4242, "dir": "/srv/links", "providers": ["claude"], "roots": ["/srv/transcripts"]}
        cases = [
            ("shared without exchange", "needs an exchange block", [room_block(kind="shared")], {}),
            ("local with exchange", "needs an exchange block", [exchange_block(room={"kind": "local"})], {}),
            ("no kind with exchange", "needs an exchange block", [room_block(exchange=shared["exchange"])], {}),
            ("a direct shared room", "is a group room", [exchange_block(room={"form": "direct"})], {}),
            ("an outside member", "member of another site", [exchange_block(room={"members": [outside]})], {}),
            ("a second exchange room", "at most 1 exchange room", [shared, exchange_block("other")], {}),
            ("a second group room", "at most 1 group room", [shared, room_block(), room_block("second")], {}),
            ("a missing key", "holds exactly", [room_block(kind="shared", exchange=without_uid)], {}),
            ("an unknown key", "holds exactly", [exchange_block(partner="south")], {}),
            ("no object", "holds exactly", [room_block(kind="shared", exchange=None)], {}),
            ("the checkout", "outside the checkout", [exchange_block(pair_file=str(checkout))],
             {"access_file": str(ROOT / "access.json")}),
            ("a grant root", "outside every grant root", [shared], {"registrations": [{**grant, "roots": [ACCESS]}]}),
            ("above a grant root", "outside every grant root", [shared],
             {"registrations": [grant, {**grant, "roots": ["/srv/transcripts", "/srv/invented/"]}]}),
            ("a registration folder", "outside every grant root", [shared],
             {"registrations": [{**grant, "dir": ACCESS}]}),
            ("a transcript folder", "outside every grant root", [shared],
             {"sessions": [dict(legacy_config()["sessions"][1], id="claude-one", transcript=f"{ACCESS}/one.jsonl")]}),
            ("another folder", "folder of the access_file", [exchange_block(pair_file="/srv/other/pair.json")], {}),
            ("the access file", "path of its own", [exchange_block(pair_file=f"{ACCESS}/access.json")], {}),
            ("a used socket", "paths of their own", [exchange_block(carrier_socket=shared["member_socket"])], {}),
            ("the wake ledger", "path of its own", [shared], {"wake_ledger": shared["exchange"]["pair_file"]}),
            ("the agent socket", "path of its own", [shared], {"agent_socket": shared["exchange"]["carrier_socket"]}),
        ]
        value = "x" * 40
        both = ":".join(("git", value))
        for field, reason, values in (
            ("site_slug", "site_slug is", ("n", "a" * 21, "-north", "north-", "North", "nor_th", "north\n", "operator",
                                           "", None, 7)),
            ("repository", "repository is", (
                f"https://{both}@git.example.org/both/record.git", f"https://{value}@git.example.org/both/record.git",
                "https://desk@git.example.org/both/record.git", f"ssh://{both}@git.example.org/both/record.git",
                f"{value}@git.example.org:both/record.git", f"{REMOTE}?access={value}", f"{REMOTE}#{value}",
                "http://git.example.org/both/record.git", "file:///srv/record.git", "/srv/record.git", "ext::sh -c id",
                "ssh://-oProxyCommand=id/record.git", "git@-oProxyCommand:record.git", "git@git.example.org:-record.git",
                "https://git.example.org/", "https://git.example.org/a b",
                "https://git.example.org:99999/both/record.git", "ssh://git.example.org:0/both/record.git",
                REMOTE + "\n", "", None, [REMOTE])),
            ("pair_file", "absolute path", ("pair.json", "", None)),
            ("carrier_socket", "absolute path", ("carrier.sock", None)),
            ("carrier_uid", "unprivileged UID", (0, -1, True, "4250", None)),
            ("operator_name", "operator_name is", ("", " North", "x" * 41, "North\ndesk", None)),
            ("operator_name", "operator_name cannot be",
             ("Operator", "operator", "YOU", "Room", "All", "Everyone", "Notice")),
            ("operator_name", "not only @ and spaces", ("@", "@@", "@ @ @")),
        ):
            cases += [(f"{field} {bad!r}", reason, [exchange_block(**{field: bad})], {}) for bad in values]
        for name, reason, rooms, fields in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(ValueError, reason) as refused:
                    self.load(*rooms, **fields)
                self.assertNotIn(value, str(refused.exception))

    def test_a_direct_call_takes_a_name_and_refuses_a_reserved_word(self):
        block = {"site_slug": "north", "repository": "git@git.example.org:both/record.git",
                 "pair_file": "/srv/x/pair", "carrier_socket": "/srv/x/carrier.sock",
                 "carrier_uid": 1234, "operator_name": "North desk"}
        self.assertEqual(site_config.parse_exchange(block).operator_name, "North desk")
        with self.assertRaisesRegex(ValueError,
                                    "The exchange operator_name cannot be Operator, You, Room, All, Everyone or Notice"):
            site_config.parse_exchange({**block, "operator_name": "Operator"})

    def test_a_pair_file_behind_a_link_into_a_grant_root_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "agents"
            root.mkdir()
            access = root.parent / "access"
            access.symlink_to(root)
            grant = {"uid": 4242, "dir": "/srv/links", "providers": ["claude"], "roots": [str(root)]}
            with self.assertRaisesRegex(ValueError, "outside every grant root"):
                self.load(exchange_block(pair_file=str(access / "pair.json")), registrations=[grant])

    def test_a_pair_file_cannot_alias_the_access_file_or_its_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            access = Path(directory).resolve() / "private"
            access.mkdir()
            alias = access.with_name("private-link")
            alias.symlink_to(access, target_is_directory=True)
            for name in ("access.json", "access.lock"):
                with self.subTest(name=name), self.assertRaisesRegex(ValueError, "path of its own"):
                    self.load(exchange_block(pair_file=str(alias / name)), access_file=str(access / "access.json"))


class ServerSiteTests(unittest.TestCase):
    def test_settings_upgrade_a_legacy_file_and_keep_grants(self):
        with tempfile.TemporaryDirectory() as directory:
            config = legacy_config()
            config["access_file"] = str(Path(directory) / "access.json")
            before = json.dumps(config, sort_keys=True)
            settings = Settings(copy.deepcopy(config))
            self.assertEqual(json.dumps(config, sort_keys=True), before)
            self.assertEqual(list(settings.sessions), ["claude-one", "claude-two"])
            self.assertEqual([s.label for s in settings.sessions.values()], ["First helper", "Second helper"])
            self.assertEqual([s.send_enabled for s in settings.sessions.values()], [True, False])
            self.assertEqual(settings.site.description()["display"]["textSize"], "standard")

    def test_settings_refuse_a_newer_schema(self):
        with self.assertRaises(ValueError):
            Settings(dict(legacy_config(), schema=SCHEMA_VERSION + 1))


if __name__ == "__main__":
    unittest.main()
