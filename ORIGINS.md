# Origins

Where each copied file of this repository came from. A file copied or adapted from elsewhere is listed with its
source, the commit it was taken at, and its notice. Upstream material from ha_codex is described in `NOTICE`. A file
not listed here or in `NOTICE` was written for this repository.

| File | Origin | Notice |
|---|---|---|
| `guard/push_guard.py` blob `492fb15b298d`, `guard/selftest.py` blob `a7712506271b`, `guard/names.example.txt` blob `6f48fc5eee5f` | copied unchanged from `guard/` of `fatherdoctor/maintainer_wiki` at commit `66a53086690d`, which holds them unchanged from the same author's starter kit at commit `7c20e0a03a31`. `git hash-object guard/<file>` shows the copy is unchanged; `guard/repo_guard.py` refuses a push that changes them (`COPIED`) and `tests/test_repo_guard.py` checks the blob ids. | MIT, Copyright (c) 2026 The Backshop; the license text is in `NOTICE` |
| `hooks/pre-push` | written for this repository: it runs `guard/repo_guard.py`, which runs the copied guard first | - |
| `guard/repo_guard.py`, `guard/terms.example.txt`, `tests/test_repo_guard.py`, `.gitignore`, `ORIGINS.md` | written for this repository; `repo_guard.py` imports the copied guard's readers and changes none of them | - |

Updating the copied guard: copy the three files from their source at a newer commit, unchanged, and update the
commit and the blob ids here and in `COPIED` in `guard/repo_guard.py` in the same pull request.
