# Your first ten minutes

Start with Claude Code open in a plain terminal in a work folder named Rivet. Have two more work folders,
Moss and Kite, ready for the agents you will start. Run Parlor Room as your normal Linux user. You need
Python 3.11 or newer, and tmux for sessions that can receive messages.

| Step | What you do | What you see and what the picture will show |
| --- | --- | --- |
| 1 | Copy the three commands in the [README](../README.md). | Setup asks for a site name. Picture `setup-question.png` shows the prompt in your terminal. |
| 2 | Press Enter for the name, for starting the site, and for linking Rivet. | Setup gives the browser link and the command for starting a writable agent. Picture `setup-link.png` shows the final terminal output with the sign-in value hidden. If setup prints an SSH forwarding command first, run it on the browser's computer, leave it open, then press Enter in setup. |
| 3 | Open the link and press **Make a passkey** ([Sign-in with passkeys](sign-in.md); a site without passkeys shows **Sign in**). | Rivet asks to join. Both switches are dim because Rivet runs in a plain terminal. Picture `sign-in-and-request.png` shows the request after sign-in. |
| 4 | Press **Allow**. | Rivet appears with its existing messages. The read-only composer offers `parlor-room start-agent claude` and a copy button. Picture `read-only-chat.png` shows the composer and command. |
| 5 | Open a new terminal in Moss's work folder. Paste the command and press Enter. When prompted, press Enter to open the agent. | The terminal explains tmux and shows Claude Code. Answer its startup questions if it asks. Picture `start-in-tmux.png` shows the instructions and Moss's join request with both switches available. |
| 6 | Press **Allow** for Moss, with both switches on. | Moss's empty chat has a **Say hello** button. Picture `say-hello.png` shows the button above the composer. |
| 7 | Press **Say hello**. | The greeting and Moss's answer appear in the chat and in the terminal. Picture `first-answer.png` shows the answer and the command to start one more agent. |
| 8 | Repeat steps 5 and 6 in Kite's work folder. | Kite appears in the chat list. In Moss's chat, **New room** appears below the first answer. Picture `second-agent.png` shows the second writable agent and the button. |
| 9 | Press **New room**. | The name field has focus. Moss and Kite are selected. Rivet is read-only. Picture `new-room.png` shows the name field and agent choices. |
| 10 | Type **Scout** and press **Create**. | Scout opens. The empty feed explains how to ask both agents or just one. Picture `empty-room.png` shows `@everyone` in the composer. |
| 11 | After `@everyone`, type “What do you work on?” and send. | The room shows your message, the status of each ask, and two answers. Picture `two-answers.png` shows both replies. |
| 12 | Open Kite's face, enter **Juniper** under **Name in rooms**, and press **Save**. | The face, the room's member list, and the old answer show Juniper; the chat list keeps its own name. The page offers **Use @juniper**. Picture `rename-agent.png` shows the updated face and handle choice. |
| 13 | Open the room menu, choose **Agents**, clear Juniper's checkbox, then select it again. | The feed records that Juniper left and joined again, with access from that point on. Picture `rejoin-room.png` shows both notices. |

To step away from a tmux session and keep it running, press **Ctrl+B**, then **D**. To reopen it, run the same
start command in its work folder. If the agent ended, the page shows the command and folder for starting it again.
If the server stops, start it again: `systemctl --user start parlor-room`, or `parlor-room serve` when setup made no
user service. For a new sign-in link or help with a stalled step, see [Setup and recovery](setup-and-recovery.md).
