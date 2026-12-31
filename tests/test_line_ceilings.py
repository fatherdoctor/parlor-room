"""Every program, page script and style file has at most 600 counted lines.

A counted line is not blank, not only a comment and not a docstring. The files that were over the limit when the rule
came stand in `line-ceilings.txt` with their count, and that number only goes down.
"""

import ast
import io
import os
import re
import subprocess
import tempfile
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST = "tests/line-ceilings.txt"
LIMIT = 600
THIRD_PARTY = "parlor_room/web/vendor/"
SKIP_FOLDERS = {"node_modules", "__pycache__"}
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


def git_names(root):
    """The names git tracks, as paths under `root`."""
    listing = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True,
                             timeout=30).stdout
    return [name for name in listing.decode("utf-8").split("\0") if name]


def walk_names(root):
    """The names of the files under `root` when there is no git data: the walk skips hidden folders and caches."""
    names = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(name for name in dirs if not name.startswith(".") and name not in SKIP_FOLDERS)
        names.extend((Path(folder) / name).relative_to(root).as_posix() for name in files)
    return names


class LineCeilingTests(unittest.TestCase):
    def ceiling_problems(self, root, list_text):
        """The sentences about the held files of `root` under `list_text`, with git data or without it."""
        if (root / ".git").exists():
            names = git_names(root)
        else:
            names = walk_names(root)
        names = [name for name in names if is_held(name) and (root / name).is_file()]
        self.assertTrue(names)
        counts = {name: counted_lines(name, (root / name).read_text(encoding="utf-8")) for name in names}
        return problems(counts, read_list(list_text))

    def test_every_tracked_file_is_within_its_ceiling(self):
        found = self.ceiling_problems(ROOT, (ROOT / LIST).read_text(encoding="utf-8"))
        self.assertFalse(found, "\n" + "\n".join(found))

    def test_a_folder_over_its_ceiling_answers_the_same_with_and_without_git_data(self):
        with tempfile.TemporaryDirectory() as place:
            root = Path(place)
            (root / "a.py").write_text("x = 1\n" * (LIMIT + 1), encoding="utf-8")
            (root / "b.py").write_text("x = 1\n", encoding="utf-8")
            (root / "docs").mkdir()
            (root / "docs" / "note.md").write_text("text\n", encoding="utf-8")
            without = self.ceiling_problems(root, "")
            subprocess.run(["git", "init", "-q", str(root)], check=True, timeout=30)
            subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, timeout=30)
            with_git = self.ceiling_problems(root, "")
            self.assertEqual(with_git, without)
            self.assertEqual(len(without), 1)
            self.assertIn(f"a.py has {LIMIT + 1} counted lines, over its {LIMIT}", without[0])

    def test_the_walk_without_git_data_keeps_the_source_and_skips_the_rest(self):
        for what, name, expected in (
            ("a plain file", "a.py", True),
            ("a file in a folder of the source", "docs/b.md", True),
            ("node_modules", "node_modules/c.py", False),
            ("a cache", "__pycache__/d.py", False),
            ("a hidden folder", ".config/e.py", False),
            ("the git folder", ".git/f.py", False),
        ):
            with self.subTest(what), tempfile.TemporaryDirectory() as place:
                root = Path(place)
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text("x = 1\n", encoding="utf-8")
                self.assertEqual(name in walk_names(root), expected)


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
