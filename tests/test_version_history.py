"""One comparison table for the checkout samples, readers and failed evidence."""
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import version_history as history
from version_samples import agy, catalog, claude, codex


def changed(records, kind):
    def write(story, turns):
        for row in records(story, turns):
            if row["type"] == kind:
                yield dict(row, type="unknown")
            else:
                yield row
    return write


class HistoryTests(unittest.TestCase):
    def test_samples(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory(dir=history.ROOT)))
        screen = catalog.lookup("agy", "1.5.30", "screen")
        self.assertIsNotNone(screen)
        generic = catalog.History(agy.records, agy.expected)
        version = "1.5.30"
        incomplete = catalog.Evidence("agy", version, "fixture", "gemini-steps", generic)
        relabeled = replace(incomplete, sample=replace(generic, reported=("agy", version)))
        wrong = replace(incomplete, sample=catalog.History(iter, iter, ("agy", "1.5.31")))

        def broken_page(change):
            original = history.TranscriptAdapter.earlier_page

            def earlier(reader, generation, cursor):
                page = original(reader, generation, cursor)
                change(page, cursor)
                return page

            with patch.object(history.TranscriptAdapter, "earlier_page", earlier):
                return history.self_test("claude", scratch).passed

        def drop_durations(page, cursor):
            for row in page["events"]:
                row.pop("duration_seconds", None)

        def incompatible(program, module, kind):
            with patch.object(module, "records", changed(module.records, kind)):
                result = history.self_test(program, scratch)
                return any(check.passed for check in result.checks)

        def evidence(entry, part="history"):
            with patch.dict(catalog.CATALOG, {("agy", version): {part: entry}}):
                return bool(catalog.lookup("agy", version, part))

        def damaged_bridge():
            original = history.CodexBridgeAdapter.earlier_page

            def earlier(reader, generation, cursor):
                page = original(reader, generation, cursor)
                page["events"].pop()
                return page

            with patch.object(history.CodexBridgeAdapter, "earlier_page", earlier):
                report = history.self_test("codex", scratch)
                return tuple(check.passed for check in report.checks)

        def valid(program):
            report = history.self_test(program, scratch)
            return report.version is None and report.passed and len(report.checks) == (2 if program == "codex" else 1)

        def missing_seed():
            try:
                with history.seed_codex("0.130.0", scratch):
                    return True
            except ValueError:
                return False

        def missing_marker():
            records = codex.records

            def without_marker(story, turns):
                for row in records(story, turns):
                    if row["payload"].get("item", {}).get("type") != "ContextCompaction":
                        yield row

            with patch.object(codex, "records", without_marker):
                return any(check.passed for check in history.self_test("codex", scratch).checks)

        for name, run, wanted in (
            ("Claude", lambda: valid("claude"), True),
            ("Antigravity", lambda: valid("agy"), True),
            ("Codex direct and owner", lambda: valid("codex"), True),
            ("owner gap only", damaged_bridge, (True, False)),
            ("Claude questions", lambda: bool(catalog.lookup("claude", "2.1.356", "menus")), True),
            ("Claude menus", lambda: bool(catalog.lookup("claude", "2.1.358", "menus")), True),
            ("reviewed menus", lambda: bool(catalog.lookup("agy", version, "menus")), True),
            ("covered", lambda: bool(catalog.lookup("agy", version, "screen", required=("ready",))), True),
            ("unrecorded", lambda: bool(catalog.lookup("agy", version, "screen", required=("wake",))), False),
            ("changed capture", lambda: evidence(replace(screen, digest=""), "screen"), False),
            ("no review", lambda: evidence(replace(screen, provenance=""), "screen"), False),
            ("incomplete capture", lambda: evidence(replace(screen, cases=("wake",)), "screen"), False),
            ("another release", lambda: bool(catalog.lookup("agy", version + "+1", "screen")), False),
            ("another program", lambda: bool(catalog.lookup("claude", version, "screen")), False),
            ("no protocol", lambda: bool(catalog.lookup("codex", "0.179.0", "protocol")), False),
            ("invented header", lambda: history.check_history("codex", "0.130.0", scratch).passed, False),
            ("app-server without a capture", missing_seed, False),
            ("screen alone", lambda: history.check_history("agy", version, scratch).passed, False),
            ("unversioned", lambda: evidence(incomplete), False),
            ("relabeled exercise", lambda: evidence(relabeled), False),
            ("wrong version", lambda: evidence(wrong), False),
            ("wrong format", lambda: evidence(screen), False),
            ("no version", lambda: history.check_history("claude", None, scratch).passed, False),
            ("wrong role", lambda: incompatible("claude", claude, "assistant"), False),
            ("missing result", lambda: incompatible("agy", agy, "GENERIC"), False),
            ("missing replacement", lambda: incompatible("codex", codex, "compacted"), False),
            ("missing marker", missing_marker, False),
            ("missing checkpoint", lambda: incompatible("agy", agy, "CHECKPOINT"), False),
            ("unknown items", lambda: incompatible("codex", codex, "event_msg"), False),
            ("wrong order", lambda: broken_page(lambda p, c: p["events"].reverse()), False),
            ("wrong time", lambda: broken_page(lambda p, c: p["events"][0].update(timestamp=1)), False),
            ("gap", lambda: broken_page(lambda p, c: p["events"].pop()), False),
            ("duplicate", lambda: broken_page(lambda p, c: p["events"].append(p["events"][0])), False),
            ("reused id", lambda: broken_page(lambda p, c: p["events"][0].update(id=p["events"][1]["id"])), False),
            ("cycle", lambda: broken_page(lambda p, c: p.update(earlier=c)), False),
            ("early end", lambda: broken_page(lambda p, c: p.update(earlier=None)), False),
            ("lost duration", lambda: broken_page(drop_durations), False),
            ("hidden context", lambda: broken_page(lambda p, c: p["events"][0].update(text="Hidden notes")), False),
        ):
            with self.subTest(name):
                self.assertEqual(run(), wanted)
                self.assertFalse(list(scratch.iterdir()))
