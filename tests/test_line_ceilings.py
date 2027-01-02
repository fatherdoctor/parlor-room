"""Every program, page script and style file has at most 600 counted lines.

A counted line is not blank, not only a comment and not a docstring. The files that were over the limit when the rule
came stand in `line-ceilings.txt` with their count, and that number only goes down. A copy without git data gets the
same answer from a walk of its folders; the folders that are no part of the source stay out of that walk.
"""

import ast
import io
import os
import re
import shutil
import subprocess
import tempfile
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST = "tests/line-ceilings.txt"
LIMIT = 600
THIRD_PARTY = "parlor_room/web/vendor/"
ADVICE = ("move a part into its own file; do not raise the number, and do not shorten or join code to win lines")

STRING = r""""(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?"""
BLOCK = r"/\*.*?(?:\*/|\Z)"
CSS_PIECE = re.compile(rf"(?P<comment>^[ \t]*//[^\n]*|{BLOCK})|(?P<code>{STRING}|\S)", re.S | re.M)
JS_PIECE = re.compile(rf"(?P<comment>//[^\n]*|{BLOCK})|(?P<space>\s+)|(?P<code>{STRING}|[\w$]+|.)", re.S)
JS_REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/\w*")
# The text of a template string, up to its end or to the next `${`.
JS_TEMPLATE = re.compile(r"(?:\\.|\$(?!\{)|[^\\`$])*(?:`|\$\{|\\?\Z)", re.S)
# After one of these a slash begins a regular expression; after anything else it divides.
BEFORE_REGEX = {"", *"(,=:[!&|?{};+-*%~^<>", "return", "typeof", "case", "in", "of", "delete", "void", "throw", "new",
                "else", "do", "yield", "await"}
NO_CODE = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}


def python_skipped(text):
    """The numbers of the lines that hold only a comment or a docstring."""
    docstrings = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstrings.append((first.lineno, first.end_lineno))
    skipped, code = set(), set()
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        rows = range(token.start[0], token.end[0] + 1)
        if token.type == tokenize.COMMENT or token.type == tokenize.STRING and any(
                start <= rows[0] and rows[-1] <= end for start, end in docstrings):
            skipped.update(rows)
        elif token.type not in NO_CODE:
            code.update(rows)
    return skipped - code


def css_pieces(text):
    """`(start, end)` of each piece of code."""
    return [piece.span() for piece in CSS_PIECE.finditer(text) if piece.lastgroup == "code"]


def js_pieces(text):
    """`(start, end)` of each piece of code. `depths` has the open braces of each `${` around this place."""
    pieces, depths, before, place = [], [], "", 0
    while place < len(text):
        piece = JS_PIECE.match(text, place)
        start, end, word = place, piece.end(), piece.group()
        place = end
        if piece.lastgroup != "code":
            continue
        if word == "`" or word == "}" and depths and not depths[-1]:
            if word == "}":
                depths.pop()
            end = JS_TEMPLATE.match(text, end).end()
            if text[start + 1:end].endswith("${"):
                depths.append(0)
                word = "{"
            else:
                word = "`"
        elif word in ("{", "}") and depths:
            depths[-1] += 1 if word == "{" else -1
        elif word == "/" and before in BEFORE_REGEX and (regex := JS_REGEX.match(text, start)):
            end, word = regex.end(), "`"
        pieces.append((start, end))
        before, place = word, end
    return pieces


def counted_lines(name, text):
    lines = text.split("\n")
    if name.endswith(".py"):
        skipped = python_skipped(text)
        return sum(bool(line.strip()) and number not in skipped for number, line in enumerate(lines, 1))
    code, row, seen = set(), 0, 0
    for start, end in (css_pieces if name.endswith(".css") else js_pieces)(text):
        row += text.count("\n", seen, start)
        last = row + text.count("\n", start, end)
        code.update(range(row, last + 1))
        row, seen = last, end
    return sum(bool(lines[number].strip()) for number in code)


def is_held(name):
    return name.endswith((".py", ".js", ".css")) and not name.startswith(THIRD_PARTY)


# Folder names that are no part of the source; a walk of the folders keeps them out.
NOT_SOURCE = {"node_modules", "__pycache__"}


def folder_names(root):
    """The held names under `root` found by a walk of its folders, for a copy without git data."""
    names = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if not name.startswith(".") and name not in NOT_SOURCE]
        for name in files:
            held = (Path(folder) / name).relative_to(root).as_posix()
            if is_held(held):
                names.append(held)
    return sorted(names)


def tracked_names(root):
    """The held names under `root`: the tracked ones when git data is there, a walk of the folders otherwise."""
    if (root / ".git").exists():
        listing = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True).stdout
        return [name for name in listing.decode("utf-8").split("\0") if is_held(name) and (root / name).is_file()]
    return folder_names(root)


def read_list(text):
    """`{path: number}` of the list."""
    ceilings = {}
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            name, number = line.rsplit(maxsplit=1)
            if name in ceilings:
                raise ValueError(f"{name} stands twice in {LIST}")
            ceilings[name] = int(number)
    return ceilings


def problems(counts, ceilings):
    """One sentence for each file that breaks the rule."""
    found = []
    for name in sorted(counts.keys() | ceilings.keys()):
        count, ceiling = counts.get(name), ceilings.get(name)
        if count is None:
            found.append(f"{name} is gone: take it out of {LIST}")
        elif count <= LIMIT:
            if ceiling is not None:
                found.append(f"{name} has {count} counted lines, within {LIMIT}: take it out of {LIST}")
        elif count > (ceiling or LIMIT):
            found.append(f"{name} has {count} counted lines, over its {ceiling or LIMIT}: {ADVICE}")
        elif count < ceiling:
            found.append(f"{name} went down to {count} counted lines: write {count} for {ceiling} in {LIST}")
    return found


class LineCeilingTests(unittest.TestCase):
    def test_every_tracked_file_is_within_its_ceiling(self):
        names = tracked_names(ROOT)
        self.assertTrue(names)
        counts = {name: counted_lines(name, (ROOT / name).read_text(encoding="utf-8")) for name in names}
        found = problems(counts, read_list((ROOT / LIST).read_text(encoding="utf-8")))
        self.assertFalse(found, "\n" + "\n".join(found))

    def test_a_copy_without_git_data_answers_as_the_same_folder_with_it(self):
        over = "".join(f"value = {n}\n" for n in range(LIMIT + 1))
        for what, layout, expected, red in (
            ("a file over its ceiling", {"big.py": over}, ["big.py"], 1),
            ("a file under node_modules", {"node_modules/big.js": over}, [], 0),
            ("a file under a cache", {"__pycache__/big.py": over}, [], 0),
            ("a file under a hidden folder", {".hidden/big.py": over}, [], 0),
            ("a file git does not hold", {"README.md": "# one\n"}, [], 0),
        ):
            with self.subTest(what), tempfile.TemporaryDirectory() as home:
                root = Path(home)
                for name, text in layout.items():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_text(text, encoding="utf-8")
                self.assertEqual(folder_names(root), expected)
                # No git data in this folder yet, so the dispatcher itself must take the walk.
                self.assertEqual(tracked_names(root), expected)
                counts = {name: counted_lines(name, (root / name).read_text(encoding="utf-8")) for name in expected}
                self.assertEqual(len(problems(counts, {})), red)
                if shutil.which("git"):
                    # Without the git program only the walk half above can run; the git half needs it.
                    # The folders that are no part of the source stand in .gitignore, as __pycache__ does here,
                    # so git names the same files the walk does.
                    outside = sorted({name.split("/", 1)[0] for name in layout if "/" in name})
                    (root / ".gitignore").write_text("".join(f"{name}/\n" for name in outside), encoding="utf-8")
                    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
                    # An empty core.excludesFile keeps a machine-wide ignore list from leaving the file unstaged.
                    subprocess.run(["git", "-C", str(root), "-c", "core.excludesFile=", "add", "--all"],
                                   check=True, capture_output=True)
                    self.assertEqual(tracked_names(root), expected)


class CounterTests(unittest.TestCase):
    def test_only_lines_of_code_count(self):
        for what, name, text, expected in (
            ("blank lines", "a.py", "a = 1\n\n   \nb = 2\n", 2),
            ("comments", "a.py", "# one\na = 1  # two\n    # three\n", 1),
            ("docstrings", "a.py", '"""One.\n\nTwo."""\nclass A:\n    """Three."""\n    def b(self):\n'
                                   '        """Four.\n        # five\n        """\n        return 1\n', 3),
            ("a docstring beside code", "a.py", 'def a(): "One."\n', 1),
            ("a string that is no docstring", "a.py", 'a = """\n# one\n\ntwo\n"""\n', 4),
            ("a formatted string", "a.py", 'a = f"""\n# {1}\n"""\n', 3),
            ("JS blank lines and comments", "a.js", "// one\n\nlet a; // two\n  /* three */\n/* four\n\n * five\n */\n", 1),
            ("JS code beside a block", "a.js", "/* one */ let a;\nlet b; /* two\n three */ let c;\n", 3),
            ("JS marks in strings", "a.js", "a('//', \"/*\");\nb('it\\'s /*');\nc();\n", 3),
            ("JS marks in a template", "a.js", "a(`/* ${b({ c: `//` })} /*\n// one\n\n`);\n// two\nd();\n", 4),
            ("JS marks in a regular expression", "a.js", "a(/[/*]\"/);\n// one\nb = c / d; // two / three\ne();\n", 3),
            ("CSS blank lines and comments", "a.css", "/* one\n two */\n\n// three\na { }\n/* four */ b { }\n", 2),
            ("CSS marks in strings and addresses", "a.css", "a { b: '/*'; }\nc { d: url(x://y); /* one\n two */ }\n", 3),
        ):
            with self.subTest(what):
                self.assertEqual(counted_lines(name, text), expected)

    def test_which_files_are_held(self):
        for name, expected in (("a.py", True), ("tests/test_a.js", True), ("parlor_room/web/a/b.css", True),
                               ("README.md", False), (THIRD_PARTY + "a.js", False)):
            with self.subTest(name):
                self.assertIs(is_held(name), expected)

    def test_the_limit_and_the_list(self):
        for what, count, ceiling, words in (
            ("at the limit", LIMIT, None, None),
            ("over the limit", LIMIT + 1, None, ADVICE),
            ("at its number", 700, 700, None),
            ("over its number", 701, 700, ADVICE),
            ("a number that went down", 699, 700, "write 699"),
            ("within the limit and still listed", LIMIT, 700, "take it out"),
            ("gone and still listed", None, 700, "take it out"),
        ):
            with self.subTest(what):
                found = problems({} if count is None else {"a.py": count}, {} if ceiling is None else {"a.py": ceiling})
                self.assertEqual(len(found), 0 if words is None else 1)
                if words:
                    self.assertIn(words, found[0])

    def test_the_list_is_read_without_its_comments_and_refuses_a_second_entry(self):
        self.assertEqual(read_list("# one\n\na.py 700\nb/c.js 601\n"), {"a.py": 700, "b/c.js": 601})
        with self.assertRaises(ValueError):
            read_list("a.py 700\na.py 800\n")


if __name__ == "__main__":
    unittest.main()
