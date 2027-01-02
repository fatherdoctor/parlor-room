# A picture in two steps

A picture is first in the folder of the agent, and then the agent gets the message. This page holds what was tried before
the build, and what follows from it.

## 1. Does a message that only names the file reach the picture?

Tried by hand on 2027-01-01 with Claude Code 2.1.358 in tmux, with a small and with a large model. The pictures were two
invented ones of the size of a phone screen (1170 by 2532), each with a word, a block of color and a number. The file names
said nothing about them. The pictures were in a folder outside the working folder of the agent.

The message was ordinary text in the form that Parlor already uses for a file, with a blank line before each reference:

    What do you see? Give the word, the color of the block and the number.

    Attached file: @"FOLDER/ID.png" (sent from the chat)

| Case | Result |
|---|---|
| One picture, the agent waits | Every detail right, first answer after 1.5 and 2.1 seconds |
| Two pictures, the agent waits | Every detail right and in order, after 1.3 and 3.3 seconds |
| A name that does not exist | No detail was invented. The agent tried to open the file. The large model then said that it is not there. |
| One picture, **the agent works** | The message waited. The picture was **not** attached: the agent opened the file itself afterward, and the details were right. |

Permissions: with an agent that waits, the picture came with the message. No tool ran and no permission question came, also
in the mode that asks for everything. For the wrong name the agent asked for permission to read, because the folder is
outside its working folder. A picture sent while the agent works takes that same way, so a question is to be expected there.

**Answer 1: yes.** For Claude Code a message can name the picture, and the terminal has nothing to swap.

**Answer 2: only while the agent waits.** A message with a picture is held until the agent is free. "Send now" can still
send it, but then the agent opens the file itself and may ask for permission first.

What the build must know:

- Check that the file is in the folder before the message goes. A wrong name costs the person a question or a strange answer.
- The message box shows one reference as it is. With two references it showed only `[Pasted text #1 +4 lines]`. A check of
  the box must accept both.
- In the record of the conversation the message with two references stands between two marks for pasted text. A reader that
  looks at the last line must take the closing mark away first.
- The record has no picture marker such as `[Image #1]`. The picture is in an entry of its own after the message, with the
  name of the file.

Not tried: other programs, pictures near the size limit, a session with a very long history, and "Send now" in the mode that
asks for everything.
