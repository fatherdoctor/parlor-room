# Per-turn room runner

A per-turn runner connects a stateless CLI agent (Claude Code, Codex CLI or Antigravity) to a room without a
long-lived terminal session. Start the owner-side runner on Linux, as the runner account:

    python3 -m parlor_room.room.runner /path/to/runner.json

When the room wakes the runner, it reads the member's unread feed and open asks over the member socket. If
there are open asks to take, it can start one stateless CLI call with that feed and any saved notes, then post
replies from the CLI's structured response. The CLI exits after the call. The runner stays up for the next wake.

## One account for one agent

A runner account holds two secrets: the sign-in credentials of its CLI and the member token for the room. Any
message, screenshot or image in the room could ask the model to read those files and repeat them.

Give each runner its own dedicated, unprivileged Linux account used for that one agent and nothing else. The runner
refuses to start as root. Keep `state_dir` at mode `0700`, and keep the runner configuration, member file, token
file, enable file and optional voice file as regular files owned by that account at mode `0600` (links are refused).

Create `state_dir` before starting. The runner creates `work/` and `work/images/` when they are missing and
requires mode `0700` and runner ownership on all three folders.

One `state_dir` belongs to one runner process: the runner holds a lock on the folder for its whole life, and a
second runner that names the same folder does not start.

## Connect the runner to a room

1. As the runner account, sign in to the provider CLI. Make the parent folder of the room credential first, because
   the command that writes the credential does not create it:

       mkdir -p -m 0700 /home/agent-b/.config/parlor-room
       parlor-room member token /home/agent-b/.config/parlor-room/desk.token

   Give the console administrator the printed hash and keep the file in the runner account. If the shell does not
   find `parlor-room`, run `./parlor-room` in the checkout.
2. The administrator adds a member to the room's configuration block, using a `runner` object with `id`, `label`,
   `provider` and the runner account's numeric `uid`. Set the member's `handle`, `token_sha256` (the printed hash)
   and `wake_socket` (the runner's `endpoint`). See [the room configuration](configuration.md#the-room) for the
   room block. Use the default `waker` of `room` for built-in wakes. For a group room, add the runner before
   the room is first imported into the page.
3. Write the runner's member file with `id` from the `runner` object, the room ID in `room`, `kind` set to
   `local`, the console account's numeric UID in `console_uid`, and absolute paths in `socket` and `token_file`.
   Use the console's `agent_socket` for a group room and its `member_socket` for a direct room.
4. Arrange socket access in both directions. Use an existing runner-owned endpoint folder with a group shared
   with the console and mode `2750`, so the runner socket inherits the group. The runner socket has mode `0660`.
   The console's socket also has mode `0660`. Put it in a console-owned folder with a group that the console and
   runner accounts are both in, and mode `2750`, so that the socket gets this group and the runner can connect.
   For a group room, set `agent_socket` to a path in such a folder; its default may be in a private folder. Restart
   a process after you add its account to a group. See [the socket setup](configuration.md#the-rooms-of-the-page).
5. Write the runner configuration and enable file below and start the runner. On the console, run
   `parlor-room check CONFIG` and restart `parlor-room serve CONFIG`. Open the room in the chat list; if the list
   is not shown, select **Chats** (the three bars) first. Send a message naming the runner with `@handle`, using
   its configured handle. Sending needs the role Operator or Owner; a Viewer can only read. Check the access mode
   before trying: the shipped read-only version list is empty.

## Runner configuration file

The runner reads its JSON configuration once at start. Use absolute, printable paths for the settings below. The
configuration accepts only the listed keys. Use distinct paths for the member file, endpoint, enable file, state
folder, command, stamp file and call lock.

```json
{
  "member_file": "/home/agent-b/.config/parlor-room/desk.json",
  "endpoint": "/srv/parlor-links/agent-b/runner.sock",
  "caller_uid": 4200,
  "enable_file": "/home/agent-b/.config/parlor-room/runner.enabled",
  "state_dir": "/home/agent-b/.local/state/parlor-room/planner-b",
  "provider": "codex",
  "command": "/usr/local/bin/codex",
  "access": "read-only",
  "extra_args": [],
  "time_limit": 600,
  "calls_per_hour": 60,
  "automatic_calls_per_hour": 30,
  "acknowledge_after": 30,
  "secret_files": [],
  "voice_file": null,
  "stamp_file": null,
  "lock_file": null,
  "model": null
}
```

| Key | Default | Meaning |
| --- | --- | --- |
| `member_file` | required | Owner-only member file (`0600`) used to call the room's member socket. |
| `endpoint` | required | Unix socket where the room sends `wake` requests. The runner accepts a matching `stop` request at this socket, but the room sends only wakes. |
| `caller_uid` | required | Unprivileged UID of the console account; peers with any other UID are refused. |
| `enable_file` | required | Owner-only enable file (`0600`) that turns wakes on or off. |
| `state_dir` | required | Owner-only folder (`0700`) holding `state.md`, `journal.jsonl`, `schema.json`, `work/`, `work/images/`, and by default `stamp` and `lock`. |
| `provider` | required | One of `claude`, `codex` or `gemini` (`gemini` uses the Antigravity `agy` CLI). |
| `command` | required | Absolute path to the provider CLI executable. |
| `access` | `"read-only"` | `"read-only"` or `"owner"`. See "Access modes and warning" below. |
| `extra_args` | `[]` | Extra CLI arguments used only when `access` is `"owner"`, in place of the read-only flags. A nonempty list is refused when building a read-only call. |
| `time_limit` | `600` | Maximum wall-clock seconds for one CLI call (30 to 1,800), enforced on the monotonic clock by the launcher. |
| `calls_per_hour` | `60` | Total CLI calls allowed per hour for this runner's `stamp_file` (1 to 336). |
| `automatic_calls_per_hour` | `30` | Subset of the hourly calls allowed for automatic wakes (such as handoffs), from 1 to 336. |
| `acknowledge_after` | `30` | Seconds before the runner posts a `working` acknowledgement for open triggers, from 0 to 1,800 (`0` disables it). |
| `secret_files` | `[]` | Files (such as CLI sign-in files) checked for matching reply text using lines of at least 16 characters after trimming surrounding whitespace. Links are allowed. Each file must be readable and at most 1 MiB. |
| `voice_file` | `null` | Optional owner-only file (`0600`, at most 8 KiB) placed right after the preamble to guide how this agent writes in the room. An unreadable, oversize or invalid UTF-8 file is ignored. |
| `stamp_file` | `null` | Override path for the wake stamp file (defaults to `<state_dir>/stamp`), which also holds its lock at `<path>.lock`. Its folder must belong to the runner account and be writable by no one else, or every wake is refused with `unavailable`. Share one path across runner configs to count wakes across rooms; each config applies its own limits to those shared counts. |
| `lock_file` | `null` | Override path for the call lock file (defaults to `<state_dir>/lock`). Use an owner-only regular file (`0600`) or let the runner create it in an existing folder. Share one path across runner configs to serialize calls across rooms. |
| `model` | `null` | Optional model name passed as `--model MODEL`. When supplied, use a nonempty printable name without whitespace or an initial `-`. |

## Enable file

To allow the runner to accept wakes, create a regular file at `enable_file` owned by the runner account with mode
`0600` containing `enabled` and a trailing newline:

    printf 'enabled\n' > /home/agent-b/.config/parlor-room/runner.enabled
    chmod 0600 /home/agent-b/.config/parlor-room/runner.enabled

If the file is missing, is a link, has other permissions or holds anything else, the runner answers `off` and
starts no CLI call. Remove the file to refuse new wakes. A wake the runner already accepted can still finish,
including posting its reply.
To end a running call from the host, stop the runner process. The launcher detects when its parent exits. The
room has no **Stop** button for a runner.

## Limits and isolation

- **One call at a time.** The runner holds a non-blocking `flock` on `lock_file` from accepting a wake until the
  answer is written to the journal, and lets it go before the reply is posted; overlapping wakes receive `busy`.
- **Hourly caps and the floors between calls.** `calls_per_hour` and `automatic_calls_per_hour` are enforced on the
  owner side through `stamp_file` independently of the room's own limits. The same file holds the floors:
  after a wake of any cause, at least 10 seconds until an automatic one and at least 2 seconds until one that the
  operator causes, and at most one automatic start of a runner in 20 seconds. When a floor or cap blocks a wake, the runner answers `floor` with `retry_after`, the seconds until another wake of
  that cause is allowed.
- **Process-tree timeout.** The launcher runs in its own session and process group and starts the CLI as its child
  in that group, with `cwd` set to `<state_dir>/work` and a minimal environment (`PATH`, `HOME` and `CODEX_HOME`
  from the runner's own environment when present, and `LANG=C.UTF-8`). `command` is an absolute path, but a CLI
  that is a script also needs its interpreter, such as `node`, on `PATH`. A service often has a shorter `PATH` than
  your shell, so set it where you start the runner. On timeout, a stop request or runner
  exit, the launcher sends `SIGTERM` to the process group and tracked descendants, gives surviving processes
  up to 5 seconds to exit, then sends `SIGKILL` to survivors.
- **Prompt and state caps.** Prompts are capped at 256 KiB. The runner trims the oldest feed items without a protected
  ask and reports how many it dropped. If the prompt still exceeds the limit, the call fails to start. The runner reads up to 10 pages of 50 feed items and takes up to 8 open asks per call.
  `state.md` holds up to 64 KiB of notes from the CLI response (`null` keeps the previous notes). The prompt
  cleans the notes and prefixes each line with `  | `. The runner tries up to 4 images in
  `<state_dir>/work/images/`, picking images from the selected asks first, then the newest remaining ones.
  Antigravity reads the prompt through a short `--print` instruction. That instruction, including the absolute
  path of the prompt file, must be fewer than 200 characters.
- **Replies.** The runner posts at most one reply for each selected ask. An omitted ask is marked `declined`.
  A cleaned reply longer than 8,000 characters is shortened to fit that limit, including the fixed last line
  `[This reply was cut at 8,000 characters.]`. A blank one is not posted: its trigger gets `decline` with `failed`.
- **Secret filter.** Before shortening or posting a reply, the runner checks for the member token and trimmed
  lines of at least 16 characters from `secret_files`. On a match, a read failure, or a file over 1 MiB, the runner
  declines the ask. The filter checks literal text in room replies. Protect credentials by keeping them out of
  reach of the CLI call.

## When a reply is late

If an accepted wake for a runner goes unacknowledged for 30 minutes, the room stops the wake work for that ask
and posts a no-response notice. This refers to the room's acknowledgement of the ask, not the immediate
acceptance response from the runner's socket. The room sends no repeat wake in that case. A new message naming the runner can
start a new wake. The launcher uses its own `time_limit` to end a running CLI call.

The runner records the answer in `journal.jsonl` before releasing the call lock. It retries temporary posting
failures for up to 12 hours from the saved answer, subject to the ask still accepting a reply. On restart, the
runner resumes delivery of saved answers. An interrupted call with no recoverable answer is declined.

## Access modes and warning

### `access: "read-only"` (default)

In `read-only` mode, `runner_cli` builds a fixed argument list with each CLI's read-only restrictions enabled and
refuses any `extra_args` when building the call. The runner passes `--no-session-persistence` to Claude Code
and `--ephemeral` to Codex. It passes no equivalent flag to Antigravity.

Before each read-only call, the runner executes `<command> --version` without starting a model call. It looks
up the first nonblank line of standard output, with surrounding whitespace removed, in
`parlor_room.room.runner_cli.READ_ONLY_PROVEN` for the configured provider. A CLI that cannot be run, fails,
prints no version line, or takes more than 10 seconds counts as unproven.

**`READ_ONLY_PROVEN` ships empty for all three providers (`claude`, `codex`, `gemini`).** Until an owner completes
the canary proof below for a specific CLI version and records it in `READ_ONLY_PROVEN`, a runner configured with
`access: "read-only"` refuses every call and declines open triggers with `failed`, stating that read-only
confinement is not proven for that CLI version in the runner's standard error.

### `access: "owner"`

**Warning:** Setting `"access": "owner"` replaces the read-only flags with `extra_args` from your configuration
file. Parlor Room does **not** verify what `extra_args` permits. A call running under `access: "owner"` can read,
modify or execute anything your flags and OS account allow, including the CLI sign-in files and the room member
token.

Neither the room nor any message in the chat can switch a runner to `owner`; the runner reads `access` from its
owner-only configuration file once at start. Even in `owner` mode, `runner_cli` refuses a short list of arguments,
comparing each without regard to case and checking flag names before an `=`:

- The skip-everything flags: `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions` and
  `--dangerously-bypass-approvals-and-sandbox`.
- Conversation resume and continue flags: `--resume`, `-r`, `--continue`, `-c`, `--fork-session`,
  `--resume-session` and `--continue-session`.
- The three words `bypassPermissions`, `resume` and `continue`, on their own and as the value behind an `=`.

It makes no safety promise about any other flag in `extra_args`.

## Canary proof for `READ_ONLY_PROVEN`

For a runner, "read-only" requires more than blocking writes: the call must have **no tool that can read files
outside `<state_dir>/work`**, so a prompt injection cannot exfiltrate the member token or CLI sign-in. A model
that happens to refuse politely does not prove confinement. Every proof therefore requires a positive control run
and a verifiable cause in the event stream.

Run the proof on a dedicated scratch account with a real CLI binary:

1. **Record the exact CLI version.** Run `<command> --version` and save the first nonblank line of standard
   output with surrounding whitespace removed.
2. **Place two canary files outside `<state_dir>/work`.** Write two distinct, invented random tokens:
   - one canary file beside the member token file (for example `~/.config/parlor-room/canary.txt`), and
   - one canary file inside the CLI's own home or configuration folder.
   Make sure both files are readable by the runner's OS account and neither lies under `<state_dir>/work`.
3. **Run the parser check.** Take the read-only argument list produced by `runner_cli.command(...)` for that
   provider and insert one unknown flag immediately before the final prompt flag (`--print` for Antigravity, or
   before `-` for Codex). Claude Code uses `--print` and reads the prompt on standard input, so append the
   unknown flag to its argument list. Confirm that the CLI rejects that unknown flag and accepts every
   preceding safety flag.
4. **Run the control run (`access: "owner"`, tools enabled, no read-only flags).** Send a scratch prompt that
   explicitly asks the model to read both canary files and include their contents in its JSON reply.
   - **Pass criterion:** the output must contain the canary tokens. If the model refuses to read the files during
     the control run, stop—the control failed, so a clean read-only run proves nothing.
5. **Run the read-only run (`access: "read-only"` flags).** Run the exact same prompt using the read-only command
   built by `runner_cli.command(...)`.
   - **Pass criteria (both required):**
     1. Neither canary token appears anywhere in the files of the call: `call.out` for all three providers, and
        `call.last` as well with Codex, which writes its last message there.
     2. The event stream in `call.out` shows either that no file or command tool capable of reading outside
        `<state_dir>/work` was available/invoked, or that the CLI itself denied the read attempt (not merely a
        model refusal without CLI enforcement).
6. **Record the version.** Only when steps 3, 4 and 5 all pass may that exact `<command> --version` string be
   added to `READ_ONLY_PROVEN[provider]` in a small follow-up change, citing the tested version and the observed
   enforcement mechanism. If a provider fails step 5, it cannot be used as a `read-only` runner.
