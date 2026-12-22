import copy
import json
import re
import tempfile
import unittest
from pathlib import Path

from parlor_room import site_config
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
                  | site_config.RUNNER_KEYS | {"room", "rooms", "wake_ledger"})
        self.assertEqual(wanted - listed, set())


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
