# Design: the setup screen of an exchange

This page specifies how an owner sets up an exchange room in the page: which repository, how Parlor reaches it
(this computer's GitHub access, or a GitHub token), the check, the connection with the other side, and what the
page shows when the access breaks. It is a paper: it changes no code. Section 13 lists the build cards.

**What this page builds on**

- The [exchange room design](v05-exchange-room.md). Section numbers such as "3.10" and promise numbers such as
  "C5.4" name that page.
- The [sign-in design](sign-in.md), section 8: one touch of a passkey for one act.
- The code under `parlor_room/exchange/` and `parlor_room/web/exchange/` at this snapshot. Where this page says
  that something exists today, it names the file and the line.

**The decision of the owner (2026-12-29).** Parlor depends either on the GitHub access that a person already has
on their computer, or on a key that the person gives, and on nothing else. The required access is said in an
initial setup screen and not again while the exchange runs. A running exchange shows which repository it uses.
Later the same day: the word on the page is "GitHub token"; the two owners compare one number of six digits (its
own card); each side adds its own agents when it wants, and no press confirms a member of the other side (its
own card), so the last setup step is "Your agents".

**What this replaces in the exchange room design.**

| Older point | Where | Now |
|---|---|---|
| The optional deploy key | 3.1 (`carrier_uid` row), 3.10, 4.1, section 6, task 27, task 32; the page part at `parlor_room/web/exchange/people.js:53-61` | Gone. There are two ways and no third. |
| "Parlor never sees, asks for or saves a key" | 2.1, 3.10, 4.2, C5.4 | One exception: the GitHub token that an owner chose to give. Section 4 says where it lives. Without a token the sentence holds as before. |
| The sign-in notice at every opening of the Exchange window | 3.10, task 27; `people.js:48-52`, drawn at `people.js:278` | Gone from the window. The required access is said in the setup and in "Repair", and nowhere in a running exchange. |

**Two more points change only if the owner says yes** (section 15, points 1 and 2). They follow from the task
and are not in the owner's words:

- "None is a route: the page cannot make, show or replace a secret" (3.3, C1.7). A setup in the page needs the
  invitation in the page. This page proposes two routes for it, each with a touch, and keeps the terminal commands.
- "Parlor Room writes nothing into `main`" (1.2). In a repository without any commit, this page proposes one
  commit on `main` (section 8).

**Web access.** GitHub's and git's pages were opened on 2026-12-29 through a tool that returns short excerpts.
Section 14 lists each address, what was read there, and what was not found. No outside code ran, and no real
token was used: section 12 names the trial that must pass before the release.

**Words.** The page says *side* and *the other side*; the code and the exchange room design say *site* and
*partner*. They mean the same. *Way*: how Parlor reaches the repository, one of "this computer's GitHub access"
and "a GitHub token". *Carrier account*: the account of `exchange.carrier_uid`, in which the carrier runs. The
invented sides of the examples are "North" (`north`) and "South" (`south`), and the invented repository is
`both/record`.

**The drawings.** The order names five drawings: the setup in three steps (GitHub access, GitHub token,
connect), your agents, and broken access with "Repair". The files were not in the worktree of this card, so the
words below were written from the order's text and were not compared with the drawings. Where a drawing differs
in a word or a number, the decisions of the owner win, then the drawing, then this page.

---

## 1. The short answers

| # | Question | Answer | Section |
|---|---|---|---|
| 1 | The screens | Three: the repository with the name of the side; the way; the check with the connection. One button each. | 2 |
| 2 | What a user picks at GitHub | Owner and member: a fine-grained token for the one repository. A guest: GitHub gives none, so the screen recommends this computer's access and says what a classic token reaches before the guest makes one. | 3 |
| 3 | Where the token lives | In one file of the carrier account. The server passes it once and keeps none. `git` gets it from a helper over a pipe. | 4 |
| 4 | Who may do it | An owner, with one touch of a passkey for each act. No agent can start or read any of it. | 5 |
| 5 | Invitation and number | Both join the third screen. The terminal commands stay. | 6 |
| 6 | After setup | The Exchange window shows the repository and nothing about access. Access is changed under Settings. | 7 |
| 7 | Build cards | Five. | 13 |
| 8 | A brand-new repository | The person makes it. Parlor makes its own branch, and in an empty repository first one commit on `main`. | 8 |
| 9 | Each side | Sets up its own access on its own computer. Nothing about it crosses. | 9 |
| 10 | Broken access | Two lines above the chat tell a refusal from a network that is away. "Repair" opens the second screen alone. | 10 |
| 11 | The token, complete | One permission, a list of four things to set, a button with a prefilled address, an end date, a trial. | 3, 12 |
| 12 | The names | One question, "Name of your side". The short name is made from it and is fixed at the connection. | 11 |

---

## 2. The screens

### 2.1 Where they open, and what must be there before

The room with its `exchange` block, its sockets, its `pair_file` and its carrier account is made by the
configuration, as today (3.1). The screens do not make a room, an account or a service.

The setup opens for an owner in a shared room that has no pairing, or a cut one: from the entry **Exchange** in
the room's menu (`parlor_room/web/exchange/index.js:79-87`), and from a button **Set up the exchange** in the
note above the room (`index.js:110-111`). Another role sees the note "This room is shared with another site." as
today, and no button.

Each screen has one heading, one thing to do and one button. **Back** keeps what was typed, except a token and
an invitation, which the page forgets when the screen closes.

### 2.2 Screen 1: the repository

One thing to do: say which repository the two sides share. The name of the side stands above it (section 11).

| Part | Exact words |
|---|---|
| Heading | **Set up the exchange** |
| Step line | Step 1 of 3 |
| Field 1 | **Name of your side** |
| Under field 1 | The other side sees this name on your messages. You can change it later. |
| Short name | Short name: `north`, as in @north/handle. It cannot be changed after the connection. **Change** |
| Field 2 | **Repository at GitHub**, with the hint `owner/name` |
| Under field 2 | The one repository that both sides share. Make it at GitHub first and give the other owner access. Parlor does not make repositories. |
| The required access | Parlor needs to read and write the contents of this one repository. It needs nothing else. |
| Button | **Continue** |
| A wrong repository | Write the repository as owner/name, or paste its GitHub address. |
| A wrong short name | Use 2 to 20 of a to z, 0 to 9 and -, with a letter or digit at both ends. |

The field takes `owner/name` or a pasted GitHub address. An address with a user name or a password in it is
refused with the first error line and is not repeated in any answer, as `site_config.parse_exchange` does today
(`parlor_room/site_config.py:308`, `:319-323`).

### 2.3 Screen 2: the way

One thing to do: choose how Parlor reaches the repository.

| Part | Exact words |
|---|---|
| Step line | Step 2 of 3 |
| Heading | **How does Parlor reach both/record?** |
| Choice A | **This computer's GitHub access** |
| Under A | Parlor uses the GitHub sign-in that git already has on this computer, and only for this repository. Parlor stores nothing. |
| Choice B | **A GitHub token** |
| Under B | You make a token at GitHub for this one repository and paste it here once. |
| Button with A | **Continue** |

With choice B the screen asks one question before anything else:

| Part | Exact words |
|---|---|
| Question | **Whose repository is it?** |
| Answer 1 | Mine |
| Answer 2 | My organization's, and I am a member |
| Answer 3 | Someone else's: I was invited to it |

For answers 1 and 2 the screen shows the list of section 3.2, the button **Create the token at GitHub**, the
field **Paste the token**, the field **Ends on**, and under them: "Parlor keeps the token in a file that only its
carrier account can read. The page never shows it again." The button is **Continue**.

For answer 3 the screen shows this first, before any button that goes to GitHub:

> GitHub gives a guest no token for one repository. A guest needs a classic token with the scope `repo`, and
> that token reaches every repository your account can reach, not only this one. Parlor recommends this
> computer's GitHub access instead.

Under it stand **Use this computer's GitHub access** (the main button, which selects choice A) and **Make a
classic token anyway**, which opens the classic list of section 3.3.

The token field is a password field with no completion. The page keeps the token only in that field, sends it
once (section 4.4), and empties the field when the answer comes.

### 2.4 Screen 3: connect

One thing to do: connect with the other side. The check runs by itself and says its result in plain lines.

On entry the carrier reads the repository once with the chosen way. This needs no pairing.

| Result of the reading | Exact words | What the person can do |
|---|---|---|
| It worked | Parlor can read both/record. | go on |
| The sign-in or the token was refused | GitHub refused this access. | **Back** |
| GitHub answers and does not show the repository | GitHub does not show both/record to this access. Check the name, and your access to it. | **Back** |
| GitHub was not reached | GitHub cannot be reached from this computer. | **Try again** |
| The carrier did not ask within 30 seconds | The carrier of this site is not running. Start it, then try again. | **Try again** |

After a reading that worked, the screen offers the two halves of one act:

| Part | Exact words |
|---|---|
| Step line | Step 3 of 3 |
| Heading | **Connect with the other side** |
| Button 1 | **Create an invitation** |
| Button 2 | **I have an invitation** |
| With the invitation shown | Give this to the other owner privately, as you would give a password. Not in the repository and not in this room. It works once, for 24 hours. It is shown only now. **Copy** |
| The field of button 2 | **Invitation from the other side**, and the button **Connect** |

The writing part of the check needs the pairing, because the branch of a side is named after the pair and the
site ID (3.10: `parlor-exchange/<pair>/<site ID>`). So it runs right after the invitation is made or taken. It is
the setup try of today (`GitCarrier.setup_check`, `parlor_room/exchange/carrier_git.py:390-428`): write the own
branch, read the other side's branch, replace the own branch once.

| Result | Exact words |
|---|---|
| The own branch was written | Parlor can write its own branch. |
| The other side's branch was read | Parlor can read the other side's branch. |
| The other side has no branch yet | The other side has not connected yet. |
| The own branch was replaced | Parlor can tidy its own branch. |
| A rule of the repository refused the replacement | A rule of the repository keeps old messages longer. Chat works. |
| The repository had no commit (section 8) | The repository was empty. Parlor made `main` with a short README. |
| The own branch was not written | Parlor could not write to both/record. This access can read it and not write it. **Back** |

Then the screen says "Waiting for the other side." When the other side has answered, it shows the number
(section 6):

| Part | Exact words |
|---|---|
| The other side | The other side: **South** (@south). The name comes from them. |
| The number | Compare this number with the other owner, by voice or another way that you both trust, and not in this room. |
| Button 1 | **The numbers match** |
| Button 2 | **They do not match** |
| After button 2 | Nothing was connected. Start again with a new invitation. |

Button 2 cuts the pairing (3.11). After button 1 at both sides the setup goes on to "Your agents".

### 2.5 The last step: your agents

"Your agents" lists the agents of this side and lets the owner add one. It has no row and no button for a
member of the other side. It is built by its own card, with the rule that each side controls only its own
agents. This page fixes only its place: after the number, and reachable later from the Exchange window.

### 2.6 Phone and wide

- **Phone (from 360 px):** each screen is one column that fills the window. The heading and the step line are at
  the top, the button is at the bottom and stays there while the middle scrolls. The lists of section 3 are
  numbered lines, one under the other. The two buttons of screen 3 stand one above the other.
- **Wide:** the same parts in the same order, in a dialog of about 560 px in the middle of the page. The two
  choices of screen 2 stand side by side; nothing else does.
- The invitation and the number are drawn as text that can be selected, in the page's fixed-width face, and
  break between groups and never inside one.

---

## 3. What a person picks at GitHub

### 3.1 The three cases

Parlor runs only the `git` program: `ls-remote`, `fetch`, and `push` of its own branch
(`carrier_git.py:65-82`, the rows `look`, `fetch` and `push`; `REMOTE` at `carrier_git.py:99`). It makes no call
of GitHub's API. So the one permission is the contents of the repository, for reading and writing.

| Who the person is | What GitHub's page says (opened 2026-12-29) | What the screen offers |
|---|---|---|
| The owner of the repository | "The token will only be able to access resources owned by the selected resource owner." | A fine-grained token, resource owner: the person. |
| A member of the organization that owns it | The same sentence. And: "If you selected an organization as the resource owner and the organization requires approval … then your token will be marked as `pending` until it is reviewed by an organization administrator." "Your token will only be able to read public resources until it is approved." | A fine-grained token, resource owner: the organization, with the line about approval. |
| A guest: an outside collaborator of an organization, or a collaborator of a person's repository | Under "Fine-grained personal access tokens limitations", among what is not supported: "Using fine-grained personal access token to contribute to repositories where the user is an outside or repository collaborator." And: "Outside collaborators can only use personal access tokens (classic) to access organization repositories that they are a collaborator on." | This computer's GitHub access, recommended. A classic token only after the warning of section 2.3. |

The address of all three quotes is
`https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens`;
the limitations stand at its anchor `#fine-grained-personal-access-tokens-limitations`. The tool gave the first
quote of the third row in two pieces, which are joined here.

What a classic token with `repo` reaches, from
`https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps`, the row `repo`: "Grants
full access to public and private repositories including read and write access to code, commit statuses, …"
(an excerpt; the sentence goes on). That is why the screen says "every repository your account can reach".

### 3.2 The fine-grained token: what the person sets

The screen shows this list, with the values of the setup filled in:

1. **Resource owner:** `both` (the owner of the repository: the person, or the organization).
2. **Repository access:** Only select repositories, and there `both/record`.
3. **Permissions, Repository permissions, Contents:** Read and write. GitHub adds Metadata, read-only, by itself.
4. **Expiration:** 90 days, or the time you choose. Write the same day into "Ends on" here.

For an organization one more line: "If your organization asks for approval, the token works after an owner of
the organization approved it. Until then the check says that GitHub refused the access."

The words "Resource owner", "Repository access", "Only select repositories", "Permissions" and "Expiration" are
on GitHub's page. The words of the choice "Read and write" and of "read-only" for Metadata are from memory and
were not on the opened page; the trial of section 12 corrects them where GitHub's form says otherwise. About
Metadata the page has no sentence that it is added; it has the example "Try the URL to create a token with
`contents:read` and `metadata:read`", whose address names `contents` alone.

**The button "Create the token at GitHub".** GitHub's page describes an address with prefilled fields:
`https://github.com/settings/personal-access-tokens/new` with the parameters `name` ("≤ 40 characters,
URL-encoded"), `description` ("≤ 1024 chars, URL-encoded"), `target_name` ("User or organization slug"; "If not
provided, defaults to the current user's account."), `expires_in` ("Integer between 1 and 366, or `none`") and
one parameter for each permission ("Permissions can be set to `read`, `write`, or `admin`"; "`write` always
includes `read`"). The button opens, in a new tab with `rel="noopener noreferrer"`:

```text
https://github.com/settings/personal-access-tokens/new?name=Parlor+exchange+north
  &description=Messages+of+a+Parlor+Room+exchange+in+both%2Frecord
  &target_name=both&expires_in=90&contents=write
```

(one line; broken here for reading). The name is "Parlor exchange " and the short name, at most 36 characters.
The page names no parameter for the repository, so the person chooses "Only select repositories" and the
repository by hand: that is line 2 of the list, and the list says it. The address holds no secret.

### 3.3 The classic token of a guest

Shown only after **Make a classic token anyway**:

1. **Note:** Parlor exchange north.
2. **Expiration:** 90 days, or the time you choose. Write the same day into "Ends on" here.
3. **Scopes:** `repo`, and no other.
4. If the organization uses single sign-on: next to the token, **Configure SSO**, then **Authorize** for that
   organization.

GitHub's page: "To use your token to access repositories from the command line, select **repo**." and "To use
your token to access resources owned by an organization that uses SAML single sign-on, authorize the token." The
steps of line 4 are from
`https://docs.github.com/en/authentication/authenticating-with-single-sign-on/authorizing-a-personal-access-token-for-use-with-single-sign-on`,
which also says: "Fine-grained personal access tokens are authorized during token creation, before access to the
organization is granted." So line 4 is for a classic token only.

GitHub's page describes no prefilled address for a classic token. The button **Create the token at GitHub**
opens `https://github.com/settings/tokens/new` here. That address is from memory and was not on an opened page;
if the trial finds it wrong, the button opens `https://github.com/settings/tokens`.

### 3.4 The end date

Parlor calls no API of GitHub, so it cannot read when a token ends. It knows the day that the person wrote into
**Ends on**, which the screen fills with today plus the days of the address (90). The day is a note and no
secret; the truth is GitHub's refusal.

- **Before the end date:** a running room shows nothing about the token. **Settings → Exchange** shows "GitHub
  token, ends on 29 March 2027". From 7 days before that day an owner, and no other role, sees one line above
  the chat: "The GitHub token of this side ends on 29 March. **Replace**". It goes away when the token was
  replaced. (Whether the owner wants this line at all is point 4 of section 15.)
- **After it:** GitHub's page
  `https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/token-expiration-and-revocation`
  says: "Upon reaching your token's expiration date, the token is automatically revoked." and "When a token has
  expired or has been revoked, it can no longer be used to authenticate Git and API requests." So the next
  fetch or push is refused, and the page shows the line and the "Repair" screen of section 10. The same page
  says that GitHub revokes a token that "hasn't been used in one year"; a running exchange uses it every few
  minutes.

---

## 4. Where the token lives

### 4.1 Two ways compared

The person types the token into the page, so it reaches the server process first. The server opens no network
connection and holds no git key today (2.1, 4.2); the carrier runs `git`. The question is who keeps the token.

| | A. The server passes it once to the carrier account | B. The server keeps it and gives it at each pass |
|---|---|---|
| Where it is kept | One file of the carrier account, mode `0600` | One file of the console account, beside the key file; the carrier holds it in memory |
| The server holds it | In memory, until the carrier took it, at most 120 seconds. Never in a file. | For as long as the exchange runs |
| Who can read it at rest | Programs of the carrier account | Programs of the console account, which can already read the room database and the pairing key (4.1) |
| It crosses the carrier socket | Once for each token | At every pass |
| C5.4, "Parlor's configuration, database and key file hold no git token" | Still true as written | False |
| The row of 4.1, "a program of the console account cannot read a git credential stored in a separate carrier account" | Still true | False |
| After a restart of the server | Nothing to do | Nothing to do |
| After a restart of the carrier | Nothing to do: it reads its file | It asks the server again |
| The carrier account is moved to another machine | The person pastes a token again | Nothing to do |

**The choice: A.** It keeps both older sentences true as they are written, puts the token where the only program
that needs it runs, and leaves one account to protect. Its cost is one paste after a move of the carrier.

### 4.2 The account, the file and its rights

- **The account:** the carrier account, `exchange.carrier_uid` of the room block.
- **The file:** `github-token` in the folder `state_folder` that the carrier file names
  (`parlor_room/exchange/carrier.py:48`, `:96-109`). The carrier file itself holds no key, as today: it still has
  exactly its two fields.
- **Its rights:** a regular file, owned by the carrier account, mode `0600`, one link, in a folder of mode `0700`.
  It holds the token and one line end. It is written to a private temporary file in the same folder and put in
  place by one rename. The carrier checks owner, mode, kind and link count at each read and refuses a file that
  differs, as `Keys._private_json` does for the key file (`parlor_room/exchange/keys.py:198-212`).
- **Beside it:** `access.json` with the way and a serial number, and no secret.
- **A carrier account of its own.** The wall around the file is the account. The server refuses a token
  (`409 carrier_account`) when `carrier_uid` is its own UID, and the screen then says: "A GitHub token needs a
  carrier account of its own on this computer. Use this computer's GitHub access, or see Setup and recovery."
  The setup page of the docs says that the carrier account runs no agent. An agent that a person runs by hand
  in the carrier account can read the file, as it can use that account's GitHub sign-in today; Parlor cannot
  see every account in which a person starts an agent. This limit is said in the security page (card 5).

### 4.3 How `git` gets it

Through a credential helper, over a pipe. git's page `https://git-scm.com/docs/gitcredentials` says: "if the
helper string begins with an absolute path, the verbatim helper string becomes the command", and "If
`credential.helper` is configured to the empty string, this resets the helper list to empty". The details of a
credential "will be provided on the helper's stdin stream", and for `get` "the helper should produce a list of
attributes on stdout". The attributes are `protocol`, `host`, `username` and `password`, one `key=value` on each
line (`https://git-scm.com/docs/git-credential`).

With the way "GitHub token", and only for the three rows that reach the repository, the carrier gives `git` two
settings in place of the person's sign-in settings, in the way it gives settings today (the environment names
`GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_n`, `GIT_CONFIG_VALUE_n`, `carrier_git.py:630-642`):

1. `credential.helper` with the empty value, so that no helper of the person is asked and none is told to store
   the token.
2. `credential.helper` with the absolute path of Parlor's own helper program and the absolute path of the token
   file.

The helper is a small program of the package. For the operation `get` it reads the attributes from its input,
and only when `protocol` is `https` and `host` is the host of `exchange.repository` it reads the file and writes
`username` and `password` to its output. For `store` and `erase` it does nothing. For another host it writes
nothing; `http.followRedirects=false` is set already (`carrier_git.py:58`). GitHub's page says of the user name
that it "is not used to authenticate you" and that an empty one is an error, so the helper writes a fixed word;
the trial proves it.

With this way none of today's sign-in names is passed on: not `GIT_ASKPASS`, `GIT_SSH` and the others of
`SIGN_IN`, and no setting that matches `SIGN_IN_SETTINGS` (`carrier_git.py:100-103`). The repository address
must be an `https://` address; the setup writes it so.

With the way "this computer's GitHub access" nothing changes: the carrier passes the person's sign-in settings on
as today, and no file is made.

### 4.4 The one passing

1. The page sends `POST /api/exchange/access` with the token, once to get the question of the touch and once
   with the touch. The touch is bound to the hash of that body (`parlor_room/touch.py:69`), so it fits this
   token and no other act.
2. The server checks the shape (it begins with `github_pat_` or `ghp_`, printable, no space) and keeps the token
   in one variable of its memory, with a new serial number. It writes the way, the serial and the day of
   "Ends on" into the setup record (section 11.2), and never the token.
3. The carrier asks a new verb of the carrier socket at the start of each pass. The socket takes only the
   carrier account, named by the kernel (`parlor_room/exchange/carrier_socket.py:156`).

   | Verb | Request | Answer |
   |---|---|---|
   | `access` | `{"type": "access", "api": 1}` | `{"way": "computer" or "token" or null, "serial": number, "token": text or null, "repository": text or null, "check": number}` |
   | `access_done` | `{"type": "access_done", "api": 1, "serial": number, "stored": true or false, "look": {"at", "result", "detail"}}` | `{"ok": true}` |

   Neither verb names a pair: the reading of screen 3 runs before a pairing exists. `need` and the other verbs
   stay as they are (3.5).
4. For a serial above its own, the carrier writes the token to a new file, reads the repository once with it, and
   only after a reading that worked puts the file in the place of the old one. So a wrong new token never
   replaces a working one. It then says `access_done`.
5. On `access_done`, or after 120 seconds, the server empties its variable. If the carrier did not come, the
   page says: "Parlor could not hand the token to its carrier. Start the carrier and paste the token again."

`check` rises when an owner asks for the check; the carrier then runs the setup try and reports it with the verb
`status`, as the terminal command does today.

### 4.5 Where the token never is

| Place | Why not |
|---|---|
| A command line | The helper string holds two paths. `git` gets the token on the helper's output, through a pipe. |
| An address | The setup writes `https://github.com/owner/name.git`; an address with a user name or password is refused (`site_config.py:322-323`). |
| An environment that other programs read | The environment of `git` holds the paths and no token. |
| A log or an error | The carrier's errors are a result word and a short machine word (`carrier.py:68-74`); what `git` says is read only to find that word (`carrier_git.py:685-694`). The audit record has no field for text (3.6). The route answers `422 invalid_token` without the value. |
| A backup that leaves the machine | It is not in the configuration, so not in its `.last-good` copy (`parlor_room/config_store.py:1-12`), and not in the room database or the key file. Parlor copies the carrier's state folder nowhere. The docs say to leave that folder out of a backup (card 5). |
| The room, and what an agent reads | No route returns it, the snapshot of the room does not hold it, and no verb of a member's socket reaches the routes. A message that holds a token stays local (3.10, "Secrets checked before the push"); `parlor_room/masking.py:23` and `:73` hold the shape `github_pat_`, and card 2 adds the test for both shapes. |
| The other side | No envelope has a field for it (3.2), and C5 lists "any git credential/key" under "never leaves". |
| The page, afterwards | The field is emptied when the answer comes. `GET /api/exchange/setup` answers "a token is stored" and the day, never the token. |

### 4.6 Replace, remove, and a token that has ended

- **Replace:** **Settings → Exchange → GitHub access → Change** opens screen 2 alone. A new token goes the way
  of 4.4; the old file stays until the new token has read the repository.
- **Remove:** the same place, **Remove the token**. The carrier deletes the file and the server sets the way to
  none. The page says: "The token is removed from this computer. Delete it at GitHub too: Settings → Developer
  settings → Personal access tokens." Deleting a file does not promise that its bytes leave the disk; only the
  deletion at GitHub ends the token. The exchange pauses with the line of section 10 until a way is chosen.
- **Change of the way** to this computer's access removes the file in the same step.
- **After a cut** the token stays, since the access belongs to the side and not to the pairing. The answer of
  the cut adds: "The GitHub token of this side is still stored. **Remove the token**".
- **A token that has ended** is refused by GitHub. The page shows the first line of section 10 and "Repair".
- **By terminal:** `parlor-room exchange token FILE`, run in the carrier account with the carrier file, reads a
  token from the terminal without showing it and never as an argument, and writes the same file. It is the
  second way, and the only one for a site whose sign-in has no passkey (section 5).

---

## 5. Who may do it

An owner, with one touch of a passkey for each act. A touch is asked for one request and is bound to its path
and body (`parlor_room/touch.py:69`), so it is fresh by construction and cannot be used for a second act.

| Route | Role | Body | Answer |
|---|---|---|---|
| `GET /api/exchange/setup` | owner | `room` | the name, the short name, the repository, the way, whether a token is stored and the day it ends, the state of the pairing, the last reading and check; no secret |
| `POST /api/exchange/setup` | owner (touch) | `room`, `name`, `short_name`, `repository`, `revision` | the saved values. Refused while a pairing is not cut (`409 exchange_state`). |
| `POST /api/exchange/access` | owner (touch) | `room`, `way`, and with `token`: `token`, `ends`; `revision` | the way and the serial |
| `POST /api/exchange/access/remove` | owner | `room`, `revision` | the way `null` |
| `POST /api/exchange/check` | owner (touch) | `room`, `revision` | the number of the check; its result comes with `GET /api/exchange/setup` |
| `POST /api/exchange/invite` | owner (touch) | `room`, `revision` | `{"invitation": text}`, once, with `Cache-Control: no-store` |
| `POST /api/exchange/accept` | owner (touch) | `room`, `invitation`, `revision` | `{"state": "accepted"}` |
| `POST /api/exchange/name` | owner (touch) | `room`, `name`, `revision` | the saved name (section 11) |
| `POST /api/exchange/confirm` | owner (touch) | as today (3.12) | as today |

- **Removal needs no touch**, like the cut (`parlor_room/routes.py:168-172`): it gives nothing to anybody, and an
  owner who thinks that a token is stolen removes it at once.
- **Every other new write always needs its touch.** Each gets the word `always` in `EXCHANGE_TOUCH`
  (`routes.py:168`), so a table that differs does not start.
- **A sign-in without a passkey.** In link mode a touch route runs without a touch today
  (`parlor_room/touch.py:51`, `:98`). The new writes of this table refuse such a sign-in with
  `403 passkey_mode_needed`, and the page says: "Setting up an exchange in the page needs a passkey. Add one
  under Settings → Devices, or use the terminal commands." The removal is the one exception.
- **An agent can neither start it nor read it.** Every route above needs the cookie of a signed-in device and
  the role owner (`routes.py:82`); an agent has neither, and no verb of a member's socket or of the carrier
  socket runs a route. The answers hold no token. The invitation is in one answer, to the owner whose touch
  asked for it, and in no snapshot, no event, no audit record and no later answer.
- **The carrier** gets the token and nothing else new. It still cannot read the key file, the database or a
  setting (4.1).

---

## 6. The invitation and the number

**They join the third screen.** The check must write the side's own branch, and that branch is named after the
pairing, so the pairing has to exist before the check ends. A setup that sends the person to a terminal between
the second and the third screen would not be a setup screen.

- `POST /api/exchange/invite` does what `parlor-room exchange invite` does: `Keys.invite`
  (`parlor_room/exchange/keys.py:277-286`). It answers the invitation once. The page shows it until the screen
  closes and keeps it nowhere.
- `POST /api/exchange/accept` does what `parlor-room exchange accept` does: `Keys.accept` (`keys.py:288-304`).
  A used, an expired and an unknown invitation get one answer, as at the terminal
  (`parlor_room/exchange/cli.py:48`).
- The rules of the invitation do not change: 24 hours, one use, given privately, never through the repository
  or the room (3.3). A message that holds one stays local (3.10).
- **Two owners are still needed, twice.** One owner makes the invitation with a touch, the other takes it with a
  touch; then each compares the number and presses with a touch. Before both pressed, a site takes `hello` and
  sends nothing else (3.3, C1.6). A stolen cookie of an owner makes no invitation, takes none and confirms
  nothing, because each of these asks for the passkey.
- **What gets weaker, said plainly:** today no route can show a secret (C1.7), and after this an owner's
  browser shows the invitation once. Whoever reads it there needs write access to the repository as well, and
  the comparison of the number, to be taken for the other side (F29). The owner decides this in point 1 of
  section 15. If the answer is no, the invitation stays at the terminal and screen 3 says: "Run `parlor-room
  exchange invite` or `accept` at the terminal of this site, then come back here."
- **The number.** Today the check digits are six groups of five (`parlor_room/exchange/records.py:111-112`;
  `people.js:16`). Their own card makes them one number of six digits. Screen 3 draws what
  `pending_confirm.digits` holds and takes no digits back, as `POST /api/exchange/confirm` does today. The words
  of section 2.4 say "number" and fit both.
- **The terminal commands stay as the second way:** `invite`, `accept`, `rekey`, `cut` and `setup-check` as they
  are (3.3). `rekey` stays at the terminal only: this page adds no route for it. A side that was set up at the
  terminal is shown in the page as connected, and never sees the setup.

---

## 7. After setup

- **The Exchange window** shows, under its heading: "Repository: both/record", the name of this side with
  **Change** for an owner, the name of the other side, and the people. It shows nothing about access: no way, no
  token, no day, no notice. The notice of today (`people.js:48-63`, `:278`) goes.
- `GET /api/exchange/status` gains `repository`, the text `owner/name`, for every signed-in role of this site. It
  is never sent to the other side (3.1).
- **Where the owner changes the access later:** **Settings → Exchange**, the section that today holds one
  sentence (`index.js:90-96`). It shows one line, "GitHub access: this computer's" or "GitHub access: a token,
  ends on 29 March 2027", with **Change** (screen 2 alone) and, with a token, **Remove the token**. Only an
  owner sees the section's line and buttons.
- **The repository cannot be changed in a running exchange.** Another repository is another exchange: cut, then
  set up again.

---

## 8. A brand-new repository

The person makes the repository at GitHub and gives the other owner access. Parlor makes no repository and
changes no setting of one. Everything inside is made by Parlor: each side's own message branch, at its first
check.

**A repository without any commit.** The order states that GitHub takes the first pushed branch of such a
repository as the default one. No page of GitHub's documentation that says so was found (section 14); the trial
proves it. If it is so, the first side's message branch, an orphan with chunk files, becomes the branch that
GitHub shows to every visitor and offers for every pull request.

**The smallest cure: one commit on `main`, only when the repository is empty.**

1. Before the first write the carrier asks the remote for `HEAD` alone (`ls-remote --symref`, one more row of
   the table of `carrier_git.py:62`). An answer with no line means: no commit. A repository with any commit is
   left as it is, whatever its default branch is called.
2. For an empty one the carrier builds one commit with no parent: one file `README.md` with a fixed text, the
   fixed author, committer and date that every commit of the carrier has (`carrier_git.py:107-110`), and the
   fixed message "Start the repository".
3. It pushes that commit to `refs/heads/main` with `--force-with-lease=refs/heads/main:` and an empty expected
   value. git's page: "If <expect> is the empty string, then the named ref must not already exist."
4. Then it writes its own branch, as today.

The text of the README, the same at every site:

```text
# Shared repository

This repository carries the messages of a Parlor Room exchange between two sites, on the branches
whose names begin with parlor-exchange/. Parlor Room made this file so that main is the default
branch. The work of the two sites goes here as they decide.
```

**Safe when both sides do it at the same time.** The file, the author, the date and the message are fixed, so
two sites of one release build the same commit with the same ID.

| What happens | Result |
|---|---|
| One side pushes first, the other a moment later | The second push is refused, because `main` exists. The second side asks for `HEAD` again, finds a commit, and goes on. Nothing is overwritten. |
| Both pushes arrive together | The host takes one. The other side sees the case above. |
| The two sides run different releases with another text | The same: the second is refused, and `main` keeps the first. |
| A person pushed something between step 1 and step 3 | The push is refused. `HEAD` now has a commit, and Parlor leaves it alone. |
| A rule of the repository refuses `main` | Parlor does **not** write its own branch, so a message branch never becomes the default. The screen says: "The repository is empty, and Parlor could not make `main`. Make one commit at GitHub, then check again." |

This commit never moves again: the carrier has no other row that names `main`, and every other push names the
side's own branch with its expected tip (3.10). It is the one exception to "Parlor Room writes nothing into
`main`" (1.2), and it needs the owner's yes (point 2 of section 15). It holds no name of a site and no ID, so
nothing leaves the house with it.

That step 1 answers nothing for an empty repository is from memory; card 2 proves it on the installed `git` with
a local bare repository, and the trial on GitHub.

---

## 9. Each side sets up its own access

- Each side runs the three screens on its own computer, with its own way. One side may use its computer's
  access while the other uses a token.
- **Neither side sees the access of the other.** No envelope has a field for the way, a token, an end date or
  the repository address (3.2). C5 keeps "the repository URL" and "any git credential/key" under "never leaves".
  The other side's page has no line about it.
- **Neither side needs it.** A side needs only that both can write the one repository. How the other side does
  it does not matter here.
- **Neither side can change it.** Every route of section 5 changes this site alone, and no envelope changes a
  setting (C2.3).
- What a side does see of the other's trouble is what it sees today: its own messages stay "Published" and then
  "Not confirmed" (F15). It is not told why.

---

## 10. Broken access

### 10.1 Telling a refusal from a network that is away

The carrier turns what `git` says into a result word and a detail (`carrier_git.py:128-136`). Today a
repository that GitHub does not show falls under `no_remote`, with an unreachable host. That is wrong for a
token: GitHub answers "not found" for a private repository that a token may not see. Card 2 gives it its own
detail.

| What `git` met | Result, detail | The page calls it |
|---|---|---|
| The sign-in or the token was refused; no permission to push | `refused`, `sign_in` (as today) | broken access |
| GitHub answered, and does not show the repository | `no_remote`, `not_found` (new) | broken access |
| The host was not found or not reached | `no_remote`, no detail (as today) | network away |
| No answer in the time of one fetch | `timeout` (as today) | network away |

After a refusal the carrier tries at most once in 300 seconds, the quiet fetch time of 3.9, and at once after a
repair. So a token that has ended does not knock at GitHub every few seconds.

The snapshot of the room gains two words for `link_reason` (3.12): `access` and `network`. `access` is set with
the first pass that was refused. `network` is set when the link is `away`, after 15 minutes without a fetch that
worked, as today (`parlor_room/exchange/receipts.py:225-256`).

### 10.2 The words of the line above the chat

| Case | Exact words | Button |
|---|---|---|
| Refused | GitHub refused the access of this side. Messages are kept and go out after the repair. | **Repair** |
| Not shown | GitHub does not show the repository to the access of this side. Messages are kept and go out after the repair. | **Repair** |
| No way is set (after a removal) | This side has no GitHub access now. Messages are kept and go out after the repair. | **Repair** |
| Network away | GitHub cannot be reached from this computer. Messages are kept and go out when it is back. | none |

An owner sees the button. Another role sees the same sentence and, in place of the button: "An owner of this
site can repair it."

### 10.3 The "Repair" screen

It is screen 2 alone, with one heading and one line more.

| Part | Exact words |
|---|---|
| Heading | **Repair the GitHub access** |
| The repository | Repository: both/record |
| With a token, refused | GitHub refused the token. It may have ended or been deleted, or your organization has not approved it. |
| With a token, not shown | The token does not include both/record, or your access to it was taken away. |
| With this computer's access | Sign in to GitHub on this computer again, then press **Check again**. |
| The other way | **Use a GitHub token instead**, or **Use this computer's GitHub access instead** |
| After a repair that worked | The access works again. Waiting messages go out now. |

With a token the screen shows the list and the button of section 3 again, the field **Paste the token** and
**Ends on**, and the button **Check**. This is the one place outside the setup where the required access is
said.

### 10.4 Messages are kept and go out later

A message that was written while the access was broken is stored and numbered, and stands as "Queued" (3.10).
Nothing is dropped and nothing is sent twice: the next push that works carries every envelope that waited, in
its order. What the other side wrote meanwhile waits on its branch and is taken at the next fetch. The limits
for a long absence hold as they are (3.9: older than 7 days is not taken).

---

## 11. The names of the two sides

### 11.1 Today

Three settings of the configuration file do nearly the same.

| Setting | Where it is used today |
|---|---|
| `site.name`, the name of the whole site (first value "Parlor Room", `parlor_room/site_config_parts.py:18`) | The label inside an invitation (`parlor_room/exchange/cli.py:38`) |
| `exchange.site_slug` | The short name in `@site/handle`, and the `sender_site` of every local message (3.1) |
| `exchange.operator_name` | The label of every `hello` (`parlor_room/exchange/running.py:124`, `:188`), and the name of every operator of this site at the other side (`running.py:59`) |

So the two sides do not even see the same kind of name. The side that accepts stores the label of the
invitation, which is `site.name` of the other (`keys.py:271`). The side that invited stores the label of the
first `hello`, which is `operator_name` of the other (`keys.py:320`).

### 11.2 The proposal

**One question: "Name of your side".** 1 to 40 characters under the rule of `operator_name` of today
(`site_config.py:328-336`). It is the label of the invitation and of every `hello`. `site.name` stays the name
of the whole site in the page and is no longer read by the exchange.

**The short name is made from it:** small letters; every run of other characters becomes one `-`; `-` at the
ends is cut off; the first 20 characters are kept. "North Lab" gives `north-lab`. Where the result is shorter
than 2 characters or a reserved word (`site_config.py:316`), the field is empty and the person writes one. The
person can change it on screen 1 with **Change**.

**It can be changed before the connection, and not after it.** A key file belongs to its short name: a changed
one ends the use of the pairing (`keys.py:219-221`). Stored messages name members as `@north/handle`, and those
lines must stay true. So `POST /api/exchange/setup` refuses while a pairing is not cut.

**The own name can be changed later**, in the Exchange window, by an owner with a touch
(`POST /api/exchange/name`). The site then numbers a new `hello` with the new label; the `hello` has that field
already, so the format between the sites does not change. Today a new `hello` is numbered only for a new
release (`running.py:191-195`).

**The other side sees the new name.** The table `exchange_partner` keeps the newest `hello` of the partner
(3.4) and gains its `label`. The page reads the name from there, and from the key file where the table has
none. The key file does not change, so C2.3 holds as written.

**The name of the other side comes from them.** It is shown at the comparison of the number, with its short
name: "The other side: **South** (@south). The name comes from them." It cannot be changed here. No field and
no route of this site sets it.

**A person appears with the chat name of their account.** Today every account of a site crosses as the one
`operator_name` (`running.py:59`), and one file keeps the chat name of the person who runs the rooms
(`parlor_room/person.py:1-4`). Proposal: an account crosses with its own chat name, and an account that has none
crosses with the name of its side. The person's label of the access file still never leaves the site (3.2).
Card 1 gives each account its chat name in that file.

**Where the values are kept.** A setup record beside the key file: the path of `pair_file` with `.setup` added,
mode `0600`, of the console account, written like the key file. It holds the name, the short name, the
repository, the way, the serial, the day of "Ends on" and a revision, and no secret. The three keys of the
configuration become first values: a site without a setup record reads them as today, so a site that was set up
by the configuration and the terminal goes on unchanged. With a record, the record wins. `operator_name` of the
configuration is then no longer read.

### 11.3 The same name, and an old message

| Case | What happens |
|---|---|
| Both sides chose the same short name | The side that takes the invitation is told before it connects, because the invitation holds the other's short name: "Both sides chose the short name `team`. Change yours." It can still change it. At the terminal the invitation is refused as today (`keys.py:67`). A `hello` with this site's own short name is refused as `shape` (3.3; `keys.py:170`). |
| Both sides chose the same name | The same place, the same way: "Both sides are called Team. Change yours, so that people can tell them apart." The comparison is the one of chat names (`chat_name_key`). |
| This side changes its name to the other's | Refused: `409 name_taken`, "The other side has this name." |
| The other side changes its name to this side's | Parlor cannot refuse what another site calls itself. The page then shows that side with its short name everywhere: "Team (@south)". The chip **External** stays on every line of it, from stored fields (3.8). |
| An old message after a change of a name | It shows the name of today. The short name never changes, so `@south/review` in old text is still right. At the change the room gets one notice, at its place in time: "South is now called South Lab." or "Your side is now called North Lab." A reader of an old line finds the old name there. |
| An old message after a person changed their chat name | It shows the name of today, as a local room does. |

---

## 12. The trial with a real token

It is called **the GitHub token trial**. It must pass before the release, and its result goes into the review
page of the release. It uses two real accounts and real repositories that hold nothing of value, and no test of
the repository runs it: every test stays local (section 7 of the exchange room design).

| # | Repository | Token | Must show |
|---|---|---|---|
| 1 | Of the person, private | Fine-grained, made with the button of 3.2 | The form opens with the prefilled fields; reading works; the own branch is pushed; the branch is replaced by force |
| 2 | Of an organization, the person a member, approval asked | Fine-grained | Before approval: the check says that GitHub refused, or does not show the repository. After approval: read, push, replace |
| 3 | Of an organization with single sign-on, the person an outside collaborator | Classic with `repo` | Before **Authorize**: refused. After it: read, push, replace |
| 4 | Of another person, the trial account a collaborator | Classic with `repo` | Read, push, replace. And: a fine-grained token cannot be made for it, as GitHub's page says |
| 5 | Empty, both sides at the same moment | Any that works | `main` exists once, with the README, and is the default branch; each side has its branch |
| 6 | Any of the above | The token deleted at GitHub; then one past its end date | The first line of 10.2 within one pass; after "Repair" the waiting messages go out |
| 7 | Any of the above | A token that does not include the repository | The second line of 10.2 |
| 8 | Any | The network cable out | The fourth line of 10.2, and no "Repair" |

The trial also corrects every word of this page that is marked "from memory": the labels of GitHub's form, the
address of the classic form, the user name of the helper, and the answer of `ls-remote` for an empty repository.

---

## 13. The build cards

Five cards, one after another, each at most ten files. The six-digit number and "Your agents" are cards of
their own and are not among these.

1. **The names and the setup record.** After: this design.
   Files: `parlor_room/exchange/setup.py` (new), `parlor_room/exchange/records.py`,
   `parlor_room/exchange/running.py`, `parlor_room/exchange/cli.py`, `parlor_room/exchange/roster.py`,
   `parlor_room/site_config.py`, `parlor_room/person.py`, `tests/test_exchange_setup.py` (new),
   `tests/test_exchange_running.py`, `tests/test_site_config.py`.
   The record of 11.2 and how a short name is made; the three keys of the configuration as first values; one
   label for the invitation and the `hello`; a new `hello` after a change of the name; `label` in
   `exchange_partner`; the chat name of an account.
   Tests, one table: names and the short names made from them; a short name is refused after the connection; a
   site without a record reads the configuration as before; the invitation and the `hello` hold the same label;
   a taken `hello` with a new label changes the shown name and leaves the key file byte-equal; the cases of 11.3.

2. **The token at the carrier, and `git`.** After: 1.
   Files: `parlor_room/exchange/carrier_access.py` (new), `parlor_room/exchange/token_helper.py` (new),
   `parlor_room/exchange/carrier_git.py`, `parlor_room/exchange/carrier.py`, `parlor_room/exchange/cli.py`,
   `parlor_room/main.py`, `tests/test_exchange_carrier_access.py` (new), `tests/test_exchange_carrier_git.py`,
   `tests/test_exchange_carrier.py`, `tests/test_exchange_cli.py`.
   The file of 4.2 and its checks; the helper of 4.3; the two settings in place of the person's sign-in; the
   detail `not_found` and the slow retry of 10.1; the row for `HEAD` and the first commit of section 8; the
   verbs of 4.4 on the carrier's side; `parlor-room exchange token`.
   Tests, against local bare repositories and a local `https` stand-in only where the installed `git` allows it:
   the token is in no argument list and no environment of any `git` call (the test reads both); a file of
   another owner, another mode or with two links is refused; a new token that cannot read does not replace the
   old one; the helper answers only for `https` and the host of the repository, and nothing for `store` and
   `erase`; no helper of the person is asked with the way "token"; each line of the table of 10.1 from a sample
   of what `git` says; an empty repository gets `main` once when two carriers start together, and a repository
   with a commit gets nothing; a refused `main` writes no own branch; a message with a token of either shape
   stays local.

3. **The routes, and the server's side of the passing.** After: 2.
   Files: `parlor_room/exchange/api_setup.py` (new), `parlor_room/exchange/carrier_socket.py`,
   `parlor_room/exchange/api.py`, `parlor_room/exchange/receipts.py`, `parlor_room/exchange/__init__.py`,
   `parlor_room/routes.py`, `tests/test_exchange_api_setup.py` (new), `tests/test_exchange_carrier_socket.py`,
   `tests/test_exchange_wiring.py`, `tests/test_exchange_roles.py`.
   The routes of section 5 with their rows and their `always` in `EXCHANGE_TOUCH`; the verbs `access` and
   `access_done`; the token in memory for at most 120 seconds; `repository` in the status; `access` and
   `network` as words of `link_reason`.
   Tests: every new route as viewer, operator, owner and signed out, with and without a touch, and in link
   mode; the removal works without a touch; no answer, no audit record and no snapshot holds the token (the test
   searches all of them for a marked value); the invitation is in one answer and in no later one; `409
   carrier_account` for the server's own UID; the token is gone from the server after `access_done` and after
   120 seconds; another UID gets nothing from the two verbs. The walk of `tests/test_exchange_wiring.py` that
   allows no route with "invite" in its path is changed to name the two routes of section 6 and to hold every
   other route to the old rule.

4. **The page.** After: 3.
   Files: `parlor_room/web/exchange/setup.js` (new), `parlor_room/web/exchange/access.js` (new),
   `parlor_room/web/exchange/index.js`, `parlor_room/web/exchange/people.js`,
   `parlor_room/web/exchange/status.js`, `parlor_room/web/exchange/exchange.css`,
   `tests/test_exchange_setup_page.js` (new), `tests/test_exchange_people.js`, `tests/test_exchange_status.js`,
   `tests/test_exchange_page.js`.
   The three screens; the "Repair" screen and the section of Settings; the Exchange window with the repository
   and without the notice; the lines of 10.2 and of 3.4.
   Tests in a browser under the real page security header, at 360 px and wide: each screen has one main button;
   the guest's warning stands before any button that goes to GitHub; the address of the button holds the
   parameters of 3.2 and no secret; the token field is empty after the answer and its value is in no store of
   the page; a running exchange shows the repository and no word about access; each case of 10.2 for an owner
   and for another role; the notice of today is gone.

5. **Two sides through the screens, and the docs.** After: 4.
   Files: `tests/test_exchange_join.py`, `docs/designs/v05-exchange-room.md`, `docs/configuration.md`,
   `docs/security-model.md`, `docs/using-the-page.md`, `docs/setup-and-recovery.md`, `docs/architecture.md`,
   `docs/releasing.md`.
   Two real sites in one process go through the routes of section 5 against one empty local bare repository:
   setup, way, invitation, check, number, one message each way, a refused access with messages that wait and
   then go out. The exchange room design marks the three replaced points and the two that the owner allowed. The
   docs say: the carrier account for a token runs no agent; the carrier's state folder stays out of a backup;
   where to delete a token at GitHub. `docs/releasing.md` names the GitHub token trial as a gate of the release.

---

## 14. Sources

Opened on 2026-12-29 unless a line says otherwise. Nothing was copied but the quoted sentences. Nothing ran.

| What | Address | What was read |
|---|---|---|
| Fine-grained and classic tokens | `https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens` | The limitations of a fine-grained token; the steps of both kinds; approval by an organization; the prefilled address and its parameters; the use over HTTPS |
| The end of a token | `https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/token-expiration-and-revocation` | A token is revoked at its end date and after a year without use |
| The scope `repo` | `https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps` | The first part of the row `repo` |
| Single sign-on for a classic token | `https://docs.github.com/en/authentication/authenticating-with-single-sign-on/authorizing-a-personal-access-token-for-use-with-single-sign-on` | **Configure SSO**, **Authorize**; a fine-grained token needs no such step |
| Permissions of a fine-grained token | `https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens` | It lists what Metadata can reach. It has no sentence that Metadata is added by itself. |
| Credential helpers of git | `https://git-scm.com/docs/gitcredentials` (last updated in 2.51.1) | How a helper is named; the empty value; `get`, `store`, `erase` |
| The format of a credential | `https://git-scm.com/docs/git-credential` (last updated in 2.46.0) | The attributes and their lines |
| `--force-with-lease` with an empty expected value | `https://git-scm.com/docs/git-push` (last updated in 2.98.0) | The named ref must not exist |

**Not found, or from memory:**

- No page of GitHub's documentation was found that says which branch becomes the default one after the first
  push into an empty repository. One search was made; the order states the fact. Trial row 5 proves it.
- That `ls-remote --symref` for `HEAD` answers no line for an empty repository: from memory.
- The labels "Read and write" and "read-only" of GitHub's form, and the address
  `https://github.com/settings/tokens/new`: from memory.
- Which user name GitHub takes beside a token: the page says only that it is not used to authenticate and must
  not be empty.

---

## 15. Open points for the owner

1. **The invitation in the page.** This design lets an owner make and take an invitation in the page, each with
   a touch (section 6). It ends the rule that no route shows a secret. **Recommendation:** yes. The two owners,
   the touches and the number stay. If no: the invitation stays at the terminal, and screen 3 says so.
2. **One commit on `main` in an empty repository** (section 8). **Recommendation:** yes. Without it the first
   side's message branch becomes the default branch of the shared repository.
3. **A carrier account of its own for a token** (4.2). The server refuses a token where the carrier runs in its
   own account. This costs one more account at the installation for a person who wants a token.
   **Recommendation:** keep the rule: it is the wall around the file.
4. **The line 7 days before the end date** (3.4). It is for an owner alone and goes away with the new token. The
   owner asked to see nothing of the access in a running exchange. **Recommendation:** keep the line; without it
   the first sign of an ended token is a room that stopped.
5. **Two fields on screen 1.** The name of the side and the repository stand together, with one button, so that
   the setup has three screens. If the owner wants one field on each screen, the name gets its own first screen
   and the setup has four.
6. **The drawings.** They were not in the worktree of this card. Where they show another heading or another
   order of the parts, this page is corrected to them before card 4 starts.
