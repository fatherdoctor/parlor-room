# AGENTS.md

Parlor Room is a browser interface for coding agent sessions that already run on a host (Claude Code, Codex,
Gemini CLI): one Python process, standard library only, with a page in plain ES modules. Nothing in this repository
deploys or installs anywhere; a person runs it on their own machine. For what it does and how a person installs
it, read `README.md`.

## Commands

Run every command from the repository root.

- Test, Python: `python3 -m unittest discover -s tests -v` - green ends `OK` (skips are normal). Python 3.11 or
  later. The `test_release_check` cases need `setuptools` and `wheel` as wheels in `/usr/share/python-wheels`;
  without them they fail at "installing backend dependencies", which is the machine, not the change.
  `test_generic_copy` reads the git-ignored vocabulary list `guard/terms.txt` (the maintainer gives it) and fails
  without it; where you cannot have the list, set `PARLOR_NO_TERMS=1` and say so in the pull request.
- Test, one Python file: `python3 -m unittest discover -s tests -p "test_windows_codex.py"`. Use `discover`: the files
  share helpers, so running one by its path needs `tests` on `PYTHONPATH`. The Windows tests skip on other systems.
- Test, page: `for t in tests/test_*.js; do node "$t" >/dev/null || echo "FAILED $t"; done` - green prints nothing.
  Node 22. Four of them (`grep -l playwright tests/*.js`) need Playwright with Chromium.
- Check, page syntax: `for f in parlor_room/web/*.js parlor_room/web/*/*.js; do node --input-type=module --check <
  "$f"; done` - green prints nothing.
- Check, a release: `scripts/release_check.sh REPOSITORY COMMIT_OR_TAG [LOCAL_WHEELHOUSE]` - clones that exact
  commit, installs it offline, runs both suites and the installed page; exit 0 is green. It refuses to run without
  the vocabulary list (`guard/terms.txt` in a local REPOSITORY, or the file `PARLOR_TERMS` names), and verifies a
  release only when the vocabulary scan ran with that list and passed.
- Build: none. There is no bundler and no `npm install`.
- Run: `./parlor-room setup CONFIG`, then `./parlor-room serve CONFIG` (loopback, port 8447). `./parlor-room key
  CONFIG http://127.0.0.1:8447` prints a sign-in link and needs a terminal; keep the link out of logs.
- Install the push guard, once per clone: `git config core.hooksPath hooks`. Every push then runs
  `guard/repo_guard.py`, which runs the copied `guard/push_guard.py` and this repository's rules; exit 0 is clean.
  Check a branch by hand: `python3 guard/repo_guard.py --remote origin`. Test the copied guard alone:
  `python3 guard/selftest.py --guard-only` - green ends `all pass` (`--check-hook` reports this repository's hook as
  unverified wiring, because it is not the copied two-line stub; `tests/test_repo_guard.py` tests the hook instead).
  The private lists `guard/names.txt` and `guard/terms.txt` are git-ignored. `guard/terms.txt` is required by
  default: with it missing, unreadable or empty the guard refuses the push (exit 2). Where an outside contributor
  cannot have `guard/terms.txt`, set `PARLOR_NO_TERMS=1` to skip only the listed-word check with a warning while all
  other checks still run; the maintainer runs the full scan at review. With no `guard/names.txt` the copied guard
  says its names check is off. On Windows Git Bash, `hooks/pre-push` checks `python3`, `python`, then `py -3` and
  skips stubs that fail to run. Never push past a refusal (`--no-verify`).
- Before a push: both test commands and the syntax check, green.

## Layout

| Path | What is there |
|---|---|
| `parlor_room/` | the server: `server.py` (HTTP, routes, the command line), `assets.py` (the page-file table, scanned from `web/` at start), one module per concern (`access.py`, `registry.py`, `config_store.py`, `site_config.py`, `audit.py`, ...) |
| `parlor_room/*_adapter.py`, `*_terminal.py`, `codex_read_bridge.py`, `terminal_owner.py` | the provider adapters and the owner-side pieces |
| `parlor_room/web/` | the page: `index.html` (the stylesheet links and the v0.1 markup), `app.js` (a small entry module), `modules.js` (the list of modules), `core/` (store, requests, stream, slots, and the v0.1 helpers in `legacy-dom.js`), `lib/`, `vendor/`, and one folder per feature with its `index.js` and stylesheets: `shell/` (color tokens at the top of `shell/app.css`), `sessions/`, `messages/`, `composer/`, `approvals/`, `menu/`, `settings/`, `room-feed/` (the room), `search/` (the search line and its results), and the stubs `room-controls/` and `room-mute/`. The other scripts and stylesheets directly in `web/` only forward a v0.1 address to the moved file; `theme.js` there holds the browser bar colors |
| `probes/` | test-only gates for scratch sessions; never wired into the server |
| `tests/` | `test_*.py` (unittest) and `test_*.js` (plain Node scripts); `tests/web_source.js` is how tests find page files |
| `scripts/release_check.sh` | the release check |
| `parlor_room/onboard/` | setup, agent discovery, joining, the agent helper, and the page's Allow decisions |
| `scripts/parlor-agent` | the older setup, phone HTTPS, and removal commands in `docs/first-install.md` |
| `guard/`, `hooks/pre-push` | the push guard: `push_guard.py` and `selftest.py` copied unchanged (`ORIGINS.md`), `repo_guard.py` with this repository's rules (word list, id and address shapes, session links, license and list files, pushes to `main`), the example lists; the hook runs `repo_guard.py` |
| `ORIGINS.md` | where each copied file came from, with its commit |
| `docs/` | reference for people: setup, configuration, linking agents, the page, the security model |
| `docs/releasing.md` | the steps of a release, with the review of the whole code and its levels |
| `example.config.json` | a loopback starter configuration |

## Rules

- New code goes into the module that owns it. A change that fits no module changes the design first; do not add a
  shared catch-all file.
- A `.py`, `.js` or `.css` file has at most 600 lines without blanks, comments and docstrings (`tests/test_line_ceilings.py`).
  Over it, move a part into its own file; a number in `tests/line-ceilings.txt` only goes down, never by joining lines.
- The page has no build step. Today it is plain ES modules; new UI from v0.2 on uses Preact with htm, loaded as
  files in the repository, still with no build step. A new script or stylesheet needs no table row: put it in the
  folder of its module under `parlor_room/web/`, one level deep, and `parlor_room/assets.py` serves it from the
  table it scans at start. Only `.html`, `.js`, `.css`, `.webmanifest` and `.png` files with plain names
  (`[A-Za-z0-9._-]`) are served; a link, a dot file, any other kind and anything deeper is left out. Tests reach
  page files through `tests/web_source.js`.
- Python uses the standard library only. No runtime package, no asset from another site, no call to an outside
  service.
- Copied or adapted code comes only from a permissively licensed source, and its copyright lines and license go
  into `NOTICE` in the same pull request.
- Tests use synthetic conversations and local sockets only. No test sends a message to a real agent.
- No real person's name, household detail, address, hostname, account, token or transcript in any file, test,
  commit or pull request. Use invented values.
- Every change starts from an issue, claimed before work starts; one change per pull request, with tests, as
  `CONTRIBUTING.md` says. A fix rides only in a pull request that already changes that file, or is asked first.
- A behavior change updates the `docs/` page it touches in the same pull request; `README.md` changes only when
  what a person sees or installs changes.
- Sending and approvals default to off. A change to access, grants, input gates or the audit records says its
  safety reasoning in the pull request and adds tests that fail without it.
- Commit messages end with a `Co-Authored-By:` line for the agent, never a link to an agent session.
- The project license is `LICENSE` at the root (MIT); third-party notices go in `NOTICE`. The push guard
  refuses any other license file, the private lists, a push to `main`, a commit that does not end with its
  `Co-Authored-By:` line, and work-item ids, private host addresses and listed words in any file, message, path or
  branch name. A false refusal of an id or an address gets
  `guard: allow <reason>` on that line; a listed word never does.
- US English in code, comments, docs and commit messages. Comments say why.

## Release

1. In a pull request titled `Release <version>`, set `version` in `pyproject.toml`. No other change moves it.
2. Run `scripts/release_check.sh` on the merge commit; it must exit 0.
3. The maintainer tags that commit `v<version>`. There is no release workflow.

## Do not touch

- `main`, tags and releases - the maintainer's.
- The existing entries in `NOTICE` - upstream copyright text; add, never edit.
- `probes/` - test-only; never import it from `parlor_room/` or run it against a live session.
- `guard/push_guard.py`, `guard/selftest.py`, `guard/names.example.txt` - copies; update them from their source,
  never edit them here (`ORIGINS.md`).
- `guard/names.txt`, `guard/terms.txt` - the private lists; git-ignored, never committed.
- Real configuration, access files and transcripts - they stay outside the repository, on the host.

## Read more

- `README.md` - what it is and how a person starts it.
- `docs/two-copies.md` - a second copy to build on, beside the one that a person uses every day.
- `CONTRIBUTING.md` - issues, claims, plan changes and pull requests.
- `docs/security-model.md` - what the room checks before it reads or sends; read it before you change access or input.
- `docs/configuration.md`, `docs/linking-agents.md` - every configuration field and both ways to add a session.
