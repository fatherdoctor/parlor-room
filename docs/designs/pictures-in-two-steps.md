# A picture in two steps

A picture is first in the folder of the agent, and then the agent gets the message. This page holds what was tried before
the build, and what follows from it.

## 1. Does a message that only names the file reach the picture?

**Yes, for Claude Code.** Tried by hand on 2027-01-01 with Claude Code 2.1.358 in tmux and with the code of Parlor's branch
`release/v0.6` at commit 88423d2 (its version line still says 0.5.0-beta.2).

How: `pictures.attempt` of that code checked each picture and wrote it into the folder that it chooses for the agent's
account. For the trial, the variable that names this folder pointed to an empty one, so the pictures of a running Parlor
stayed out of it. It is outside the agent's working folder, as the usual one is. Then the message went into the terminal as
pasted text and Enter. The agent asked for everything (no permission was given before). Each case ran once with a small
and once with a large model.

The pictures were invented: 1170 by 2532 points, each with a word, a block of color and a number of four digits. Neither
the file name nor the message said anything about them. The message had the form that `files.reference` gives:

    [Ask for the word, block color, and number in each picture.]

    Attached file: @"FOLDER/ID.png" (sent from the chat)

The times count from Enter, first for the small and then for the large model.

| Case | Elapsed | Result |
|---|---|---|
| One picture, the agent waits | answer after 0.8 and 1.1 seconds | Every detail matched. No permission question. |
| Two pictures, the agent waits | answer after 0.9 and 1.3 seconds | Every detail matched, in order. No permission question. |
| A name that does not exist | permission question after 1.3 and 1.9 seconds, answer after 4.2 and 7.2 seconds | No detail was invented. The agent tried to open the file, looked into the folder, and said that the picture is not there. |
| One picture, the agent writes an answer | the message waited 4.0 and 7.9 seconds for the end, answer after 5.5 and 9.1 seconds | The picture came with the message. Every detail matched. No permission question. |
| One picture, the agent runs a command | permission question after 5.1 and 5.7 seconds, answer after 6.5 and 7.1 seconds | The message went into the running work **without** the picture. The agent opened the file itself, after a yes to the question. Every detail matched. |

The times of the wrong name and of the running command contain the yes, which came at once.

**Answer 1.** Naming the file is enough for Claude Code, so it is used there. The terminal has no picture to swap.

**Answer 2.** A message to an agent that works waits. When the agent only writes, the message comes after the answer, with
the picture. When a tool runs, the message comes in the middle of the work, and the agent opens the file itself. In the
mode that asks for everything, a permission question comes then. The page shows such a question, so a person can answer it.

Seen in an earlier trial of the same day, where the version of Parlor was not written down:

- Check that the file is in the folder before the message goes. A wrong name costs the person a question or a strange answer.
- The message box shows one reference as it is. With two references it showed only `[Pasted text #1 +4 lines]`. A check of
  the box must accept both.
- In the record of the conversation the message with two references stands between two marks for pasted text. A reader that
  looks at the last line must take the closing mark away first.
- The record has no picture marker such as `[Image #1]`. The picture is in an entry of its own after the message, with the
  name of the file.

Not tried: other programs, pictures near the size limit, a session with a very long history, and "Send now" in the mode that
asks for everything.
