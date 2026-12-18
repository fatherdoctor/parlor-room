# Sources: open-source code Parlor Room can reuse

Parlor Room's own part is the bridge: how messages reach and leave a running agent session (the terminal gates and
transcript readers in `parlor_room/`). The chat room around it (message list, composer, threads, mentions, receipts,
mute, unread counts, search, themes, settings and mobile layout) already exists in other open-source projects. This
folder says where, so a change can reuse tested code instead of writing it again.

Check this folder before you design or build a user interface feature.

## What is here

- [index.md](index.md): one row per [roadmap](../../ROADMAP.md) feature, with the best source and a second choice
  (project, file and effort), the work Parlor still owns, and the framework fit of each project (as is, adapt or
  learn only for React, Preact and plain browser modules).
- `projects/<name>.md`: one page per project, with its license, copyright line, pinned commit, stack and verdict,
  then one section per reusable piece: the roadmap feature, the file and line range at the pinned commit, a
  permalink, what it does, its dependencies, the effort, and the traps (most of all, how it sanitizes Markdown and
  HTML from an agent).

## The projects

| Project | License | Verdict |
|---|---|---|
| [AgentWebUI](projects/agentwebui.md) | MIT | take code |
| [Alibaba ChatUI](projects/alibaba-chatui.md) | MIT | take code |
| [assistant-ui](projects/assistant-ui.md) | MIT | take code |
| [big-AGI](projects/big-agi.md) | MIT | take pattern |
| [Deep Chat](projects/deep-chat.md) | MIT | take code |
| [Hugging Face Chat UI](projects/huggingface-chat-ui.md) | Apache-2.0 | take code |
| [nanobot](projects/nanobot.md) | MIT | take code |
| [OpenClaw](projects/openclaw.md) | MIT | take code |
| [The Lounge](projects/thelounge.md) | MIT | take code |
| [Zulip](projects/zulip.md) | Apache-2.0 | take code |

Each project page pins the commit it read (12-character IDs, read on December 17, 2026). A line range is true at
that commit only. Before you copy, open the permalink, not the project's current branch.

## License rule

Take code only from MIT, BSD, Apache-2.0, ISC or a similar permissive license. From GPL, AGPL, LGPL or a
source-available license, take the idea and the pattern, never the code. From a project with no license, take ideas
only.

When you copy code:

1. Read the linked license at the pinned commit.
2. Add the project's exact copyright lines and its license text to [`NOTICE`](../../NOTICE).
3. For Apache-2.0, include the license, keep the notices that apply and mark what you changed.
4. Check the separate licenses of dependencies, fonts and bundled code.
5. Name the project, file and pinned commit in your pull request.

## How a change uses it

Each user interface change names its source from [index.md](index.md), or says why none fits. A change that copies
code adds its `NOTICE` entry in the same pull request. A new source, a new pin or a corrected line range changes this
folder in its own pull request.
