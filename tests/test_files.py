"""The list of the files that a person sends, the folder of the owner, and the line of a message. All names, sessions
and contents are invented."""

import io
import os
import stat
import tempfile
import threading
import time
import tracemalloc
import unittest
import zipfile
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from parlor_room import files, pictures
from parlor_room.room.pipeline import Refusal

DAY = 24 * 3600
CLIENT, OTHER = f"{1:032x}", f"{2:032x}"
SUBMISSION, SECOND = f"{11:032x}", f"{12:032x}"
PDF = b"%PDF-1.7 invented"


def zipped(entries, method=zipfile.ZIP_STORED):
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=method) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return target.getvalue()


def office(main, **more):
    return zipped({"[Content_Types].xml": "<x/>", main: "<x/>", **more})


def opened(kind):
    return zipped({"mimetype": f"application/vnd.oasis.opendocument.{kind}", "content.xml": "<x/>"})


def compressed(method, size=40):
    """An odt whose type entry unpacks to `size` MiB, from a few KB."""
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", compression=method) as archive:
        archive.writestr("content.xml", "<x/>")
        with archive.open("mimetype", "w") as entry:
            for _ in range(size):
                entry.write(bytes(1024 * 1024))
    return target.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.now = time.time()

    def refused(self, code, error, call, *args):
        with self.assertRaises(Refusal) as caught:
            call(*args)
        self.assertEqual((caught.exception.code, caught.exception.error), (code, error))


class CheckTests(Case):
    def test_names(self):
        for name, kind in (("notes.txt", "txt"), ("Report.PDF", "pdf"), ("a b (2).Docx", "docx"), ("été.md", "md"),
                           ("x" * 116 + ".csv", "csv")):
            with self.subTest(name):
                self.assertEqual(files.checked_name(name), kind)
        for name in (None, 5, "", "a/b.txt", "a\\b.txt", "a\0b.txt", "a\nb.txt", "a\u202eb.txt", "a\u2028b.txt",
                     "a\udc80.txt", ".hidden.txt", "-flag.txt", " a.txt", "a.txt ", 'a".txt', ".txt",
                     "x" * 117 + ".csv", "é" * 99 + ".txt"):
            with self.subTest(name=name):
                self.refused(422, "file_name", files.checked_name, name)
        for name in ("noextension", "txt", "macro.docm", "tool.exe", "a.pdf.", "page.html"):
            with self.subTest(name=name):
                self.refused(415, "file_type", files.checked_name, name)

    def test_good_content_of_each_kind(self):
        good = {"txt": b"one\ttab\f\r\n", "md": b"# Title", "csv": b"a,b\n1,2\n", "pdf": PDF,
                "docx": office("word/document.xml"), "xlsx": office("xl/workbook.xml"),
                "pptx": office("ppt/presentation.xml"), "odt": opened("text"), "ods": opened("spreadsheet"),
                "odp": opened("presentation")}
        self.assertEqual(set(good), set(files.KINDS))
        for kind, data in good.items():
            with self.subTest(kind):
                preview = files.checked_content(kind, data)[0]
                self.assertEqual(bool(preview), kind in files.TEXT_KINDS)

    def test_the_preview_of_a_text(self):
        self.assertEqual(files.checked_content("txt", b"\xef\xbb\xbfa\r\nb\rc"), ("a\nb\nc", 3, False))
        self.assertEqual(files.checked_content("txt", b"a\n" * 3000), ("a\n" * 2000, 3000, True))
        self.assertEqual(files.checked_content("txt", b"x" * 4000)[2], False)

    def test_content_that_is_not_what_the_name_says(self):
        self.refused(422, "file_empty", files.checked_content, "txt", b"")
        many = {f"{number}.xml": "" for number in range(files.MAX_ENTRIES)}
        for name, kind, data in (
                ("a pdf named txt", "txt", PDF + b"\x00\xff"), ("UTF-16", "txt", "text".encode("utf-16")),
                ("UTF-16 without a mark", "csv", "text".encode("utf-16-le")), ("an escape", "md", b"a\x1b[2J"),
                ("a C1 control", "txt", "a\x9bb".encode()), ("a text named pdf", "pdf", b"hello"),
                ("a plain zip", "docx", zipped({"a.txt": "a"})), ("no zip", "xlsx", PDF),
                ("the part of another kind", "pptx", office("word/document.xml")),
                ("no content types", "docx", zipped({"word/document.xml": "<x/>"})),
                ("macros", "docx", office("word/document.xml", **{"word/VBAProject.bin": "m"})),
                ("too many entries", "docx", office("word/document.xml", **many)),
                ("another type", "odt", opened("spreadsheet")), ("a longer type", "odt", opened("text-template")),
                ("no document", "odt", zipped({"mimetype": "application/vnd.oasis.opendocument.text"})),
                ("no type", "ods", zipped({"content.xml": "<x/>"})), ("cut", "odp", opened("presentation")[:40])):
            with self.subTest(name):
                self.refused(415, "file_content", files.checked_content, kind, data)

    def test_empty_required_office_parts(self):
        for kind, main in (("docx", "word/document.xml"), ("xlsx", "xl/workbook.xml"),
                           ("pptx", "ppt/presentation.xml")):
            for empty in ("[Content_Types].xml", main):
                with self.subTest(kind=kind, empty=empty):
                    parts = {"[Content_Types].xml": "<x/>", main: "<x/>"}
                    parts[empty] = ""
                    self.refused(415, "file_content", files.checked_content, kind, zipped(parts))

    def test_a_type_entry_that_is_compressed_is_not_unpacked(self):
        right = "application/vnd.oasis.opendocument.text"
        for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA, zipfile.ZIP_DEFLATED):
            data = compressed(method)
            with self.subTest(method):
                tracemalloc.start()
                try:
                    self.refused(415, "file_content", files.checked_content, "odt", data)
                    self.assertLess(tracemalloc.get_traced_memory()[1], 4 * 1024 * 1024)
                finally:
                    tracemalloc.stop()
                self.refused(415, "file_content", files.checked_content, "odt", zipped({"mimetype": right}, method))


class ListTests(Case):
    def setUp(self):
        super().setUp()
        self.list = self.open_list()

    def open_list(self):
        return files.Files(self.folder, clock=lambda: self.now)

    def save(self, client=CLIENT, data=b"first\n", name="notes.txt", session="rivet", device="phone"):
        return self.list.save(session, device, client, name, data)

    def begin(self, file_id, submission=SUBMISSION, device="phone", again=None):
        return self.list.begin(submission, "rivet", device, [file_id], "Look", again)

    def path(self, record):
        return self.folder / "images" / "files.sqlite" / f"{record['id']}.bin"

    def test_a_record_and_its_bytes(self):
        self.assertFalse(self.list.exists())
        record = self.save()
        self.assertEqual(record, {"id": record["id"], "name": "notes.txt", "kind": "txt", "size": 6, "lines": 1,
                                  "preview": "first\n", "cut": False, "removed": False})
        self.assertEqual(self.path(record).read_bytes(), b"first\n")
        self.assertEqual(stat.S_IMODE(self.path(record).stat().st_mode), 0o600)
        self.assertEqual(self.list.take("rivet", record["id"], "phone"), (record, b"first\n"))
        self.assertIsNone(self.list.open)

    def test_take_is_for_the_session_and_the_device_that_uploaded(self):
        record = self.save()
        for session, device, file_id in (("moss", "phone", record["id"]), ("rivet", "tablet", record["id"]),
                                         ("rivet", "phone", OTHER), ("rivet", "phone", "../x")):
            self.refused(404, "no_file", self.list.take, session, file_id, device)
        self.path(record).write_bytes(b"other\n")
        self.refused(404, "no_file", self.list.take, "rivet", record["id"], "phone")

    def test_the_size_limit_and_the_checks_come_before_any_file(self):
        with patch.object(files, "MAX_BYTES", 5):
            self.refused(413, "body_too_large", self.list.save, "rivet", "phone", CLIENT, "a.txt", b"123456")
        self.refused(415, "file_content", self.list.save, "rivet", "phone", CLIENT, "a.pdf", b"text")
        self.refused(422, "invalid_message", self.list.save, "rivet", "phone", "x", "a.txt", b"text")
        self.assertFalse(self.list.exists())

    def test_a_repeat_and_a_conflict(self):
        record = self.save()
        self.assertEqual(self.save(), record)
        self.refused(409, "file_conflict", self.save, CLIENT, b"second\n")
        self.refused(409, "file_conflict", self.save, CLIENT, b"first\n", "other.txt")
        self.assertNotEqual(self.save(session="moss")["id"], record["id"])
        self.assertNotEqual(self.save(device="tablet")["id"], record["id"])

    def test_the_upload_limits_of_a_device(self):
        for number in range(pictures.MAX_WAITING):
            self.save(f"{number:032x}")
        self.refused(429, "rate_limited", self.save, f"{99:032x}")
        self.save(f"{99:032x}", device="tablet")

    def test_the_limit_of_all_files_together(self):
        with patch.object(files, "TOTAL_BYTES", 12):
            old = self.save()
            new = self.save(OTHER)
            self.refused(507, "files_full", self.save, f"{3:032x}")
            for record, submission in ((old, SUBMISSION), (new, SECOND)):
                self.begin(record["id"], submission)
                self.list.end(submission, "delivered", f"event-{submission}")
            self.now += DAY + 1
            self.save(f"{4:032x}")
            self.assertFalse(self.path(old).exists())

    def test_a_waiting_file_goes_after_an_hour(self):
        record = self.save()
        self.now += 3599
        self.list.sweep()
        self.assertTrue(self.path(record).exists())
        self.now += 2
        self.list.sweep()
        self.assertFalse(self.path(record).exists())
        self.refused(404, "no_file", self.list.take, "rivet", record["id"], "phone")

    def test_a_sent_file_and_its_preview_go_after_thirty_days(self):
        record = self.save()
        self.begin(record["id"])
        self.list.end(SUBMISSION, "delivered", "event-1")
        self.now += 30 * DAY
        self.list.sweep()
        self.assertFalse(self.path(record).exists())
        self.assertEqual(self.list.seen("rivet", {"event-1": ("Look", record["id"], record["name"])}),
                         {"event-1": {**record, "preview": "", "removed": True}})
        self.refused(410, "file_gone", self.list.take, "rivet", record["id"], "phone")
        self.refused(410, "file_gone", self.save)

    def test_a_restart_leaves_an_open_send_unsure_and_removes_strays(self):
        record = self.save()
        self.begin(record["id"])
        stray = self.path({"id": OTHER})
        stray.write_bytes(b"left")
        stray.chmod(0o600)
        self.list = self.open_list()
        self.list.start()
        self.assertEqual(self.begin(record["id"]).state, "unsure")
        self.assertFalse(stray.exists())
        self.assertTrue(self.path(record).exists())

    def test_one_submission_has_one_file_and_a_second_send_a_copy(self):
        first, second = self.save(), self.save(OTHER)
        self.refused(422, "file_count", self.list.begin, SUBMISSION, "rivet", "phone", [first["id"], second["id"]], "Look")
        self.assertTrue(self.begin(first["id"]).started)
        self.assertFalse(self.begin(first["id"]).started)
        self.refused(409, "file_unavailable", self.begin, first["id"], SECOND)
        self.list.end(SUBMISSION, "unsure")
        copy = self.begin(first["id"], SECOND, again=SUBMISSION).pictures[0]
        self.assertNotEqual(copy, first["id"])
        self.assertEqual(self.list.take("rivet", copy, "phone"), ({**first, "id": copy}, b"first\n"))

    def test_seen_ends_an_open_send(self):
        for client, submission, state in ((CLIENT, SUBMISSION, None), (OTHER, SECOND, "unsure")):
            record = self.save(client)
            reference = ("Look", record["id"], record["name"])
            self.assertEqual(self.list.seen("rivet", {"early": reference}), {})  # no submission yet
            self.begin(record["id"], submission)
            if state:
                self.list.end(submission, state)
            event = f"event-{client[-1]}"
            self.assertEqual(self.list.seen("moss", {event: reference}), {})
            self.assertEqual(self.list.seen("rivet", {
                "other-question": ("Another question", record["id"], record["name"]),
                "other-name": ("Look", record["id"], "other.txt"),
                "other-id": ("Look", f"{9:032x}", record["name"]),
            }), {})
            self.assertEqual(self.list.seen("rivet", {event: reference}), {event: record})
            with self.list.transaction() as work:
                row = work.execute("SELECT state, message_id FROM submissions WHERE id = ?", (submission,)).fetchone()
            self.assertEqual(tuple(row), ("delivered", event))
            # A second event that quotes the line shows nothing: the file stays with the message it was bound to.
            self.assertEqual(self.list.seen("rivet", {"later": reference}), {})

    def test_two_events_with_the_same_words_show_the_bound_one_only(self):
        """Once a file is bound to a message, only that event shows it. A text match serves a send that is still
        open, and one open send answers the event seen first only, whichever it is, also after a restart."""
        for number, (order, together) in enumerate((
                (("first", "second"), False), (("second", "first"), False),
                (("first", "second"), True), (("second", "first"), True))):
            with self.subTest(order=order, together=together):
                client, submission = f"{number + 1:032x}", f"{50 + number:032x}"
                record = self.save(client=client)
                self.begin(record["id"], submission)
                reference = ("Look", record["id"], record["name"])
                listing = self.open_list()
                if number % 2:
                    listing.start()  # a restart before the look: the open send is unsure now
                names = [f"event-{number}-{each}" for each in order]
                winner, other = names  # `order` is the order the two events are seen in
                if together:
                    shown = listing.seen("rivet", {name: reference for name in names})
                else:
                    shown = {}
                    for name in names:
                        shown.update(listing.seen("rivet", {name: reference}))
                self.assertEqual(shown, {winner: record})
                listing = self.open_list()  # a restart after the file is bound
                self.assertEqual(listing.seen("rivet", {other: reference}), {})
                self.assertEqual(listing.seen("rivet", {winner: reference}), {winner: record})

    def test_one_list_for_an_access_file(self):
        class Access:
            path = self.folder / "access.json"

        access = Access()
        self.assertIs(files.of(access), files.of(access))
        self.assertIsNot(files.of(access), pictures.of(access))


class OwnFilesTests(Case):
    def setUp(self):
        super().setUp()
        self.root = self.folder / "pictures"
        self.own = files.OwnFiles(self.root, clock=lambda: self.now)

    def age(self, path, seconds):
        os.utime(path, (self.now - seconds, self.now - seconds))

    def test_a_file_is_kept_privately_once(self):
        path = Path(self.own.keep(CLIENT, "Plan A.pdf", PDF))
        self.assertEqual(path, self.root / "files" / CLIENT / "Plan A.pdf")
        self.assertEqual(path.read_bytes(), PDF)
        self.assertEqual([stat.S_IMODE(each.stat().st_mode) for each in (self.root, path.parent.parent, path.parent, path)],
                         [0o700, 0o700, 0o700, 0o600])
        inode = path.stat().st_ino
        self.assertEqual(self.own.keep(CLIENT, "Plan A.pdf", PDF), str(path))
        self.assertEqual(path.stat().st_ino, inode)
        for name, data in (("Plan A.pdf", PDF + b"2"), ("Plan B.pdf", PDF)):
            with self.assertRaises(ValueError):
                self.own.keep(CLIENT, name, data)
        self.assertEqual(os.listdir(path.parent), ["Plan A.pdf"])

    def test_a_path_that_does_not_open_is_not_given(self):
        with patch.object(files.os, "rename"), self.assertRaises(OSError):
            self.own.keep(CLIENT, "a.txt", b"a")

        def other(temporary, name, src_dir_fd, dst_dir_fd):
            (self.root / "files" / CLIENT / name).write_bytes(b"b")

        with patch.object(files.os, "rename", other), self.assertRaises(ValueError):
            self.own.keep(CLIENT, "a.txt", b"a")

    def test_everything_is_checked_again(self):
        with self.assertRaises(ValueError):
            self.own.keep("../x", "a.txt", b"a")
        self.refused(422, "file_name", self.own.keep, CLIENT, "../a.txt", b"a")
        self.refused(415, "file_content", self.own.keep, CLIENT, "a.pdf", b"a")
        with patch.object(files, "MAX_BYTES", 1):
            self.refused(413, "body_too_large", self.own.keep, CLIENT, "a.txt", b"ab")
        for name in ('a"b', "a\nb", "d" * 200 + "/" + "d" * 200 + "/" + "d" * 200 + "/" + "d" * 200 + "/" + "d" * 200):
            with self.subTest(name=name), self.assertRaises(ValueError):
                files.OwnFiles(self.folder / name).keep(CLIENT, "a.txt", b"a")
        self.assertFalse(self.root.exists())

    def test_no_link_is_followed(self):
        outside = self.folder / "outside"
        outside.mkdir(mode=0o700)
        for place in ("", "files", f"files/{CLIENT}"):
            with self.subTest(place=place), tempfile.TemporaryDirectory(dir=self.folder) as name:
                root = Path(name) / "pictures"
                (root / place).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.symlink(outside, root / place)
                with self.assertRaises((OSError, ValueError)):
                    files.OwnFiles(root).keep(CLIENT, "a.txt", b"a")
                self.assertEqual(os.listdir(outside), [])
        target = outside / "target"
        target.write_bytes(b"a")
        target.chmod(0o600)
        folder = self.root / "files" / CLIENT
        folder.mkdir(mode=0o700, parents=True)
        for each in (self.root, folder.parent):
            each.chmod(0o700)
        os.symlink(target, folder / "a.txt")
        with self.assertRaises(OSError):
            self.own.keep(CLIENT, "a.txt", b"a")

    def test_an_open_folder_is_refused(self):
        self.root.mkdir()
        self.root.chmod(0o755)
        with self.assertRaises(ValueError):
            self.own.keep(CLIENT, "a.txt", b"a")

    def test_the_sweep(self):
        old, new, cut = (Path(self.own.keep(f"{number:032x}", "a.txt", b"a")) for number in (1, 2, 3))
        self.age(old, 30 * DAY)
        left = cut.parent / f"tmp-{OTHER}"
        left.write_bytes(b"part")
        self.age(left, 3601)
        self.own.sweep()
        self.assertEqual((old.parent.exists(), new.exists(), left.exists(), cut.exists()), (False, True, False, True))

    def test_the_limit_of_the_folder(self):
        with patch.object(files, "TOTAL_BYTES", 4):
            first = Path(self.own.keep(f"{1:032x}", "a.txt", b"aa"))
            second = Path(self.own.keep(f"{2:032x}", "a.txt", b"bb"))
            self.assertEqual(self.own.keep(f"{2:032x}", "a.txt", b"bb"), str(second))
            self.refused(507, "files_full", self.own.keep, f"{3:032x}", "a.txt", b"cc")
            self.age(first, DAY + 1)
            self.own.keep(f"{3:032x}", "a.txt", b"cc")
            self.assertEqual((first.exists(), second.exists()), (False, True))

    def test_two_writers_at_once_do_not_pass_the_limit_together(self):
        both, results, real = threading.Barrier(2), [], files.OwnFiles.sweep

        def sweep(own, **fields):
            real(own, **fields)
            # Without a lock both writers meet here, after the look at the total and before a write.
            with suppress(threading.BrokenBarrierError):
                both.wait(0.5)

        def write(number):
            try:
                results.append(files.OwnFiles(self.root).keep(f"{number:032x}", "a.txt", b"aaa"))
            except Refusal as refusal:
                results.append(refusal.error)

        with patch.object(files, "TOTAL_BYTES", 4), patch.object(files.OwnFiles, "sweep", sweep):
            writers = [threading.Thread(target=write, args=(number,)) for number in (1, 2)]
            for writer in writers:
                writer.start()
            for writer in writers:
                writer.join(10)
        self.assertEqual((len(results), results.count("files_full")), (2, 1))
        self.assertEqual(len(list(self.root.glob("files/*/a.txt"))), 1)

    def test_the_sweep_of_a_gate_reaches_the_files(self):
        path = Path(self.own.keep(CLIENT, "a.txt", b"a"))
        os.utime(path, (1, 1))
        with patch.dict(os.environ, {pictures.FOLDER_VARIABLE: str(self.root)}):
            pictures.owner_sweeps()()
        self.assertFalse(path.parent.exists())


class WireTests(Case):
    def test_the_bytes_of_a_header(self):
        header = files.packet({"id": CLIENT, "name": "a.txt", "size": 2, "preview": "ab"})
        self.assertEqual(header, {"id": CLIENT, "name": "a.txt", "size": 2})
        self.assertEqual(files.receive(io.BytesIO(b"ab"), header), b"ab")
        for data, change in ((b"a", {}), (b"abc", {}), (b"", {"size": 0}), (b"ab", {"id": "x"}), (b"ab", {"name": 1}),
                             (b"ab", {"size": True}), (b"ab", {"size": files.MAX_BYTES + 1})):
            with self.subTest(data=data, change=change), self.assertRaises(ValueError):
                files.receive(io.BytesIO(data), {**header, **change})

    def test_the_line_and_back(self):
        path = f"/home/x/files/{CLIENT}/Plan (A).pdf"
        for provider, mention in (("claude", "@"), ("gemini", "@"), ("codex", "")):
            line = files.reference(path, provider)
            self.assertEqual(line, f'Attached file: {mention}"{path}" (sent from the chat)')
            for question in ("Read it", "two\n\nparts\n", ""):
                self.assertEqual(files.split(f"{question}\n\n{line}"), (question, CLIENT, "Plan (A).pdf"))
        self.assertEqual(files.split(line), ("", CLIENT, "Plan (A).pdf"))
        for text in (f"{line}\nmore", f"see {line}", f"{line} ", line.replace(CLIENT, "abc"),
                     line.replace(".pdf", ".exe"), line.replace("Plan", ".Plan"), "no line"):
            with self.subTest(text=text):
                self.assertIsNone(files.split(text))

    def test_what_a_page_is_told(self):
        self.assertEqual(files.capability("claude")["asks_over"], 200000)
        self.assertEqual(files.capability("claude")["notes"],
                         {kind: "asks" for kind in ("pdf", "docx", "xlsx", "pptx", "odt", "ods", "odp")})
        self.assertEqual(files.capability("codex")["notes"]["pdf"], "tool")
        self.assertEqual(files.capability("gemini"), {"kinds": list(files.KINDS), "notes": {}, "asks_over": None})


if __name__ == "__main__":
    unittest.main()
