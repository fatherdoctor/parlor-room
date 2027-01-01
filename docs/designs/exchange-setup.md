# Design: the setup screen of an exchange

This page specifies how an owner sets up an exchange room in the page: which repository, how Parlor reaches it
(this computer's GitHub access, or a GitHub token), the connection with the other side, and what the page shows
when the access breaks. It is a design and changes no code. Section 13 lists the parts of the build.

**What this page builds on**

- The [exchange room design](v05-exchange-room.md). Section numbers such as "3.10", promise numbers such as "C5.4"
  and failure numbers such as "F15" name that page.
- The [sign-in design](sign-in.md), section 8: one touch of a passkey for one act.
- The code under `parlor_room/exchange/` and `parlor_room/web/exchange/` at this snapshot. Where this page says
  that something exists today, it names the file and the line.

**The principle.** Parlor depends either on the GitHub access that a person already has on their computer, or on a
key that the person gives, and on nothing else. The required access is said in an initial setup screen and not
again while the exchange runs. A running exchange shows which repository it uses. The words marked "approved" in
sections 2, 7 and 10 take precedence over earlier descriptions. Both owners compare six digits. Each side chooses
its own agents and can add more later. Neither owner has to confirm the other side's members.

**Before any build**, both the shared account risk (section 4.2) and the order of the pairing steps (section 6.2)
need an independent security review by a model other than Gemini. The shared account option needs a favorable
decision on that risk.

**What this replaces in the exchange room design.**

| Older point | Where | Now |
|---|---|---|
| The optional deploy key | 3.1 (`carrier_uid` row), 3.10, 4.1, section 6 | Gone. There are two ways and no third. |
| "Parlor never sees, asks for or saves a key" | 2.1, 3.10, 4.2, C5.4 | One exception: the GitHub token that an owner chose to give. Section 4 says where it lives. Without a token the sentence holds as before. |
| The sign-in notice at every opening of the Exchange window | 3.10 | Gone. The window of this snapshot has no such notice, and none comes back. |
| The number is made from the pairing alone | 3.3, "Check digits" | The inviting site draws and sends a fresh value only after pinning the other site's `hello`, which announces a value of that site (section 6.2). |
| The invitation lives 24 hours | 3.3, C1.7 | The project owner decides whether to shorten it to 2 hours (section 15, point 4). |

**The project owner decides whether to approve these three proposals** (section 15, points 1, 2 and 4):

- "None is a route: the page cannot make, show or replace a secret" (3.3, C1.7). The approved second screen has
  the invitation in the page. This page gives it two routes, each with a touch, and keeps the terminal commands.
- "Parlor Room writes nothing into `main`" (1.2). In a repository without any commit, this page proposes one
  commit on `main` (section 8).
- This page proposes shortening the invitation lifetime from 24 hours to 2 hours (section 6.1).

**Web sources.** GitHub's and git's pages were read on 2026-12-29, in short excerpts. Section 14
lists each address, what was read there, and what was not found. No outside code ran, and no real token was used:
section 12 names the trial that must pass before the release.

**Words.** The page says *side* and *the other side*; the code and the exchange room design say *site* and
*partner*. They mean the same. *Way*: how Parlor reaches the repository, one of "this computer's GitHub access"
and "a GitHub token". *Carrier account*: the account of `exchange.carrier_uid`, in which the carrier runs. In the
examples this side is "South desk", the other side is "North desk", and the repository is `north-desk/exchange`.
All three are invented.

---

## 1. The short answers

| # | Question | Answer | Section |
|---|---|---|---|
| 1 | The screens | Three: the repository and the way; the connection; your agents. One main button each. | 2 |
| 2 | What a user picks at GitHub | Owner and member: a fine-grained token for the one repository. A guest: GitHub gives none, so the page recommends this computer's access and says what a classic token reaches before the guest makes one. | 3 |
| 3 | Where the token lives | In one file of the carrier account. The server passes it once and keeps none. `git` gets it from a helper over a pipe. | 4 |
| 4 | Who may do it | An owner, with one touch of a passkey for each new act that gives something. No agent can start it, and Parlor gives no agent any of it. | 5 |
| 5 | Invitation and number | Both are on the second screen. The terminal commands stay. | 6 |
| 6 | After setup | The Exchange window shows the repository and nothing about access. Access is changed under Settings. | 7 |
| 7 | The build | Five parts, one after another. | 13 |
| 8 | A brand-new repository | The person makes it. Parlor makes its own branch. The project owner decides whether to allow one initial README commit on `main` in an empty repository. | 8 |
| 9 | Each side | Sets up its own access on its own computer. Nothing about it crosses. | 9 |
| 10 | Broken access | The line above the chat tells a refusal from a network that is away. "Repair" opens the choice of access alone. | 10 |
| 11 | The token, complete | One permission, a list of four things to set, a button with a prefilled address, an end date, a trial. | 3, 12 |
| 12 | The names | One question, "Name of your side". The short name is made from it silently and is on no screen. | 11 |

---

## 2. The screens

### 2.1 Where they open, and how to read the tables

The room with its `exchange` block, its sockets, its `pair_file` and its carrier account is made by the
configuration, as today (3.1). The screens do not make a room, an account or a service.

The setup opens for an owner in a shared room that has no pairing, or a cut one: from the entry **Exchange** in
the room's menu (`parlor_room/web/exchange/index.js:79-87`), and from a button **Set up the exchange** in the
note above the room. For an `invited` or `accepted` pairing, the owner returns directly to step 2. A return
never reveals a previous invitation (section 6.1). Another role sees no button.

Each screen has one heading, one thing to do and one main button. A field has at most one sentence under it.
Going back keeps what was typed, except a token and an invitation, which the page forgets when the screen closes.

In the tables, **approved** marks words of the approved drawings; they are fixed. **Added** marks words that a
case needs and the approved list does not have. The builder shows the added words to the project owner with the first
pictures of the page, and the project owner decides on them (section 15, point 5).

### 2.2 Screen 1: the repository and the way

One thing to do: say which repository, and how Parlor reaches it.

| Part | Exact words | |
|---|---|---|
| Heading | **Set up the exchange** | approved |
| Step line | Step 1 of 3 | approved |
| Field 1 | **Name of your side** | approved |
| Under it | The other side sees this name. | approved |
| Field 2 | **Repository** | approved |
| Hint in field 2 | owner/name | added |
| Question | **How does Parlor reach it?** | approved |
| Choice A | **This computer's GitHub access** | approved |
| Under A | It must be able to read and write there. | approved |
| Choice B | **A GitHub token** | approved |
| Under B, only when the carrier runs in the server's account | Programs running under this account, including agents, can read the token file. | added |
| With B | a hidden field for the token | approved |
| Under that field | At GitHub, choose only this repository and give it Contents: Read and write. | approved |
| Link | Not your repository? Which token you need | approved |
| Button | **Check access** | approved |

The repository field takes `owner/name` or a pasted GitHub address. An address with a user name or a password in
it is refused and is not repeated in any answer, as `site_config.parse_exchange` does today
(`parlor_room/site_config.py:316-332`).

The token field is a password field with no completion. The page keeps the token only in that field, sends it
for one passkey check (section 4.4), and empties the field when the answer comes.

**What "Check access" does.** One press, one touch: it saves the name, the repository and the way, hands a token
to the carrier, and asks for the check. The carrier then asks GitHub for the branches (reading), and asks
whether it would take a push (writing). The second is `git push --dry-run` of a commit that the carrier built
locally, so nothing is written. This check needs no pairing. That GitHub refuses a dry run to an access that may
only read is from memory; the trial proves it (section 12), and the full check of section 2.3 follows anyway.

| Result | Exact words | |
|---|---|---|
| It worked | the second screen, with "Access works" | approved |
| The token was refused | GitHub refused the token. | added |
| The sign-in was refused | GitHub refused this computer's sign-in. | approved in "Repair" |
| GitHub answers and does not show the repository | Check the repository name and your access. | added |
| It can be read and not written | You can read this repository but cannot write to it. | added |
| GitHub was not reached | GitHub cannot be reached from this computer. | added |
| The carrier did not come within 30 seconds | Start the carrier on this computer and check again. | added |
| A wrong repository | Write it as owner/name, or paste its GitHub address. | added |

Every result but the first stays on this screen, under the button.

### 2.3 Screen 2: connect

One thing to do: connect with the other side.

| Part | Exact words | |
|---|---|---|
| Step line | Step 2 of 3 | approved |
| Result of the check | Access works | approved |
| Heading | **Invite the other owner** | approved |
| Under it | Send it privately. It works once. | approved |
| Button | **Copy the invitation** | approved |
| When the other side came | North desk accepted. Do you both see this? | approved |
| The number | two groups of three digits, such as 482 135 | approved |
| The box | Yes, we both see this number | approved |
| Main button | **Connect** (off until the box is set) | approved |

**Before copying**, both owners need to know what the number checks. Keep this guidance visible on both sides
of step 2, separate from the field.

| Part | Exact words | |
|---|---|---|
| Above the invitation controls | The invitation is the key. Send it on a private channel. | added |
| Beside the number | Six digits help catch a mix-up. They cannot protect you if someone else read the invitation. | added |
| While pairing | If someone else saw the invitation, cut off and invite again. | added |
| After a refused pairing | This connection was refused. Ask the other owner what happened, then cut off and invite again. | added |
| Link | Cut off and invite again | added |

The link cuts the pairing (3.11) and invalidates the invitation. The inviting owner makes a fresh invitation
with a touch. The other owner waits for that invitation.

**The side that got the invitation** needs a place to put it. The approved list names the inviting side only, so
these words are added:

| Part | Exact words | |
|---|---|---|
| Link under the button | I have an invitation | added |
| Field | **Invitation from the other side** (a hidden field) | added |
| Button | **Accept** | added |
| An invitation that cannot be used | Ask the other owner for a new invitation. | added |
| After it | Waiting for the number from North desk. | added |
| The number came | You accepted North desk. Do you both see this? | added |

**When the numbers differ.** Under the box stands the link "We see different numbers" (added). It cuts the pairing
(3.11) and says "Nothing was connected. Invite again." (added). The cut needs no touch, as today.

**The full check.** The branch of a side is named after the pair and the site ID (3.10:
`parlor-exchange/<pair>/<site ID>`), so it can be written only when the pairing exists. Right after the
invitation is made or accepted the carrier runs the setup try of today (`GitCarrier.setup_check`,
`parlor_room/exchange/carrier_git.py:407-445`): write the own branch, read the other side's branch, replace the
own branch once. A good result says nothing, because "Access works" stands there already.

| Result | Exact words | |
|---|---|---|
| The own branch was not written | Parlor could not write to the repository. **Repair** | added |
| A rule of the repository refused the replacement | A rule of the repository keeps old messages longer. Chat works. | added |
| The other side has not come yet | nothing: the invitation stands there | |

**Connect** stays off while the own branch could not be written. After **Connect** the setup goes on to the third
screen. No message crosses before both sides pressed it (C1.6).

### 2.4 Screen 3: your agents

One thing to do: choose who of this side joins.

| Part | Exact words | |
|---|---|---|
| Step line | Step 3 of 3 | approved |
| Heading | **Your agents** | approved |
| Question | Who joins the room with North desk? | approved |
| Each agent | a box with its name and its @ name | approved |
| When it is ticked | a second box labeled **North desk may ask this agent** | approved |
| Note | Agents they ask use your account, within your limits. | approved |
| Button | **Done** | approved |

Only this side's agents appear here. In the room, the other side sees one line when agents join.

| Part | Exact words | |
|---|---|---|
| Room notice | North desk added Moss and Juniper. | approved |

### 2.5 Phone and wide

- **Phone (from 360 px):** each screen is one column that fills the window. The heading and the step line are at
  the top. The main button is at the bottom and stays there while the middle scrolls. The two choices of the way
  stand one under the other.
- **Wide:** the same parts in the same order, in a dialog of about 560 px in the middle of the page. The two
  choices of the way stand side by side; nothing else does.
- The number is drawn in the page's fixed-width face, large, and breaks only between its two groups.

---

## 3. What a person picks at GitHub

### 3.1 The three cases

Parlor runs only the `git` program: `ls-remote`, `fetch`, and `push` of its own branch (the rows `look`, `fetch`
and `push`, `carrier_git.py:66-83`; `REMOTE` at `carrier_git.py:100`). It makes no call of GitHub's API. So the
one permission is the contents of the repository, for reading and writing.

| Who the person is | What GitHub's page says (opened 2026-12-29) | What the page offers |
|---|---|---|
| The owner of the repository | "The token will only be able to access resources owned by the selected resource owner." | A fine-grained token, resource owner: the person. |
| A member of the organization that owns it | The same sentence. And: "If you selected an organization as the resource owner and the organization requires approval … then your token will be marked as `pending` until it is reviewed by an organization administrator." "Your token will only be able to read public resources until it is approved." | A fine-grained token, resource owner: the organization, with the line about approval. |
| A guest: an outside collaborator of an organization, or a collaborator of a person's repository | Under "Fine-grained personal access tokens limitations", among what is not supported: "Using fine-grained personal access token to contribute to repositories where the user is an outside or repository collaborator." And: "Outside collaborators can only use personal access tokens (classic) to access organization repositories that they are a collaborator on." | This computer's GitHub access, recommended. A classic token only after the warning of section 3.2. |

The address of all three quotes is
`https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens`;
the limitations stand at its anchor `#fine-grained-personal-access-tokens-limitations`. The first
quote of the third row was read in two pieces, which are joined here.

What a classic token with `repo` reaches, from
`https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps`, the row `repo`: "Grants
full access to public and private repositories including read and write access to code, commit statuses, …"
(an excerpt; the sentence goes on). That is why the page says "every repository your account can reach".

### 3.2 The part "Which token you need"

The link "Not your repository? Which token you need" opens this part inside the screen, under the token field.
It keeps the screen short and holds everything that a person needs only once. All its words are added words.

It asks first:

| Part | Exact words |
|---|---|
| Question | **Whose repository is it?** |
| Answer 1 | Mine |
| Answer 2 | My organization's |
| Answer 3 | Someone else's: I was invited to it |

For answers 1 and 2 it shows the list of section 3.3 and the button **Create the token at GitHub**.

For answer 3 it shows this, before any button that goes to GitHub:

> GitHub gives a guest no token for one repository. A guest needs a classic token with the scope `repo`, and
> that token reaches every repository your account can reach, not only this one. Better: use this computer's
> GitHub access.

Under it stand **Use this computer's GitHub access** (the main button, which selects that choice) and **Make a
classic token anyway**, which opens the list of section 3.4.

In each case the part ends with one sentence about the place of the token (section 4.2):

- The carrier has an account of its own: "Parlor keeps the token in a file that only its carrier account can read."
- The carrier runs in the server's account: "Programs running under this account, including agents, can read
  the token file."

The second sentence also stands under the choice **A GitHub token** itself, whether the part is open or not, because
the person must see it before the token is given. The field below keeps its one sentence.

### 3.3 The fine-grained token: what the person sets

The list, with the values of the setup filled in:

1. **Resource owner:** `north-desk` (the owner of the repository: the person, or the organization).
2. **Repository access:** Only select repositories, and there `north-desk/exchange`.
3. **Permissions, Repository permissions, Contents:** Read and write. GitHub adds Metadata, read-only, by itself.
4. **Expiration:** 90 days, or the time you choose.

For an organization one more line: "If your organization approves tokens first, this one works after the approval."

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
https://github.com/settings/personal-access-tokens/new?name=Parlor+exchange+South+desk
  &description=Messages+of+a+Parlor+Room+exchange+in+north-desk%2Fexchange
  &target_name=north-desk&expires_in=90&contents=write
```

(one line; broken here for reading). The name is "Parlor exchange " and the name of the side, cut to 40
characters. The page names no parameter for the repository, so the person chooses "Only select repositories" and
the repository by hand: that is line 2 of the list. The address holds no secret.

### 3.4 The classic token of a guest

Shown only after **Make a classic token anyway**:

1. **Note:** Parlor exchange South desk.
2. **Expiration:** 90 days, or the time you choose.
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

### 3.5 The end date

Parlor calls no API of GitHub, so it cannot read when a token ends. The part "Which token you need" has one
optional field, **Ends on**, with "Parlor reminds you 7 days before." under it. The button **Create the token at
GitHub** fills it with today plus 90 days, and the person can change it. The day is a note and no secret; the
truth is GitHub's refusal. A token that was pasted without the day gets no reminder.

- **Seven days before the recorded date**, only owners see one line above the chat, "The GitHub token ends on
  29 March." with **Replace**. Replacing or removing the token clears the reminder. A refusal replaces it with
  the repair line of section 10.
- **After it:** GitHub's page
  `https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/token-expiration-and-revocation`
  says: "Upon reaching your token's expiration date, the token is automatically revoked." and "When a token has
  expired or has been revoked, it can no longer be used to authenticate Git and API requests." So the next
  fetch or push is refused, and the page shows the line and the window of section 10. The same page says that
  GitHub revokes a token that "hasn't been used in one year"; a running exchange uses it every few minutes.

---

## 4. Where the token lives

### 4.1 Two ways compared

The person types the token into the page, so it reaches the server process first. The server opens no network
connection and holds no git key today (2.1, 4.2); the carrier runs `git`. The question is who keeps the token.

| | A. The server passes it once to the carrier account | B. The server keeps it and gives it at each pass |
|---|---|---|
| Where it is kept | One file of the carrier account, mode `0600` | One file of the console account, beside the key file; the carrier holds it in memory |
| The server holds it | In memory, until the carrier took it, at most 120 seconds. Never in a file. | For as long as the exchange runs |
| Who can read it at rest | Programs of the carrier account | Programs of the console account |
| It crosses the carrier socket | Once for each token | At every pass |
| C5.4, "Parlor's configuration, database and key file hold no git token" | Still true as written | False |
| With a separate carrier account, 4.1 "a program of the console account cannot read a git credential stored in a separate carrier account" | Still true | False |
| After a restart of the server or the carrier | Nothing to do | Nothing to do |
| The carrier is moved to another machine | The person pastes a token again | Nothing to do |

**The choice: A.** It keeps both older sentences true as they are written, puts the token where the only program
that needs it runs, and leaves one account to protect. Its cost is one paste after a move of the carrier.

### 4.2 The account, the file and its rights

- **The account:** the carrier account, `exchange.carrier_uid` of the room block.
- **The file:** `github-token` in the folder `state_folder` that the carrier file names
  (`parlor_room/exchange/carrier.py:50`, `:86-107`). The carrier file itself holds no key, as today: it still has
  exactly its two fields.
- **Its rights:** a regular file, owned by the carrier account, mode `0600`, one link, in a folder of mode `0700`.
  It holds the token and one line end. It is written to a private temporary file in the same folder and put in
  place by one rename. The carrier checks owner, mode, kind and link count at each read and refuses a file that
  differs, as `Keys._private_json` does for the key file (`parlor_room/exchange/keys.py:198-212`).
- **Beside it:** `access.json` with the way and a serial number, and no secret.

**Who can read the file depends on the account.** The proposal allows tokens in both installations.

| The carrier runs in | Who can read the file | What the page says |
|---|---|---|
| an account of its own | programs of that account; the docs will say that no agent may run there (section 13, part 5) | the first sentence of section 3.2 |
| the server's own account, the normal installation | every program of that account, an agent of the person too, as such a program can use that account's GitHub sign-in today | the second sentence of section 3.2, before the token is given |

The normal installation uses one account. Programs under that account can already use its GitHub sign-in.
They can also read a stored token file, even with mode `0600`. The page states this before the owner enters a
token. A fine-grained token for one repository limits its scope. Allowing a token here depends on the independent
security review of section 15, point 3.

### 4.3 How `git` gets it

Through a credential helper, over a pipe. git's page `https://git-scm.com/docs/gitcredentials` says: "if the
helper string begins with an absolute path, the verbatim helper string becomes the command", and "If
`credential.helper` is configured to the empty string, this resets the helper list to empty". The details of a
credential "will be provided on the helper's stdin stream", and for `get` "the helper should produce a list of
attributes on stdout". The attributes are `protocol`, `host`, `username` and `password`, one `key=value` on each
line (`https://git-scm.com/docs/git-credential`).

With the way "GitHub token", and only for the rows that reach the repository, the carrier gives `git` two
settings in place of the person's sign-in settings, in the way it gives settings today (the environment names
`GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_n`, `GIT_CONFIG_VALUE_n`, `carrier_git.py:647-659`):

1. `credential.helper` with the empty value, so that no helper of the person is asked and none is told to store
   the token.
2. `credential.helper` with the absolute path of Parlor's own helper program and the absolute path of the token
   file.

The helper is a small program of the package. For the operation `get` it reads the attributes from its input,
and only when `protocol` is `https` and `host` is `github.com` it reads the file and writes `username` and
`password` to its output. That host is fixed in the program and is never taken from the server's answer. The
carrier uses the token only with an address of the form `https://github.com/owner/name.git`; with any other
address `git` gets no helper and no token. For `store` and `erase` the helper does nothing. For another host it
writes nothing; `http.followRedirects=false` is set already (`carrier_git.py:59`). GitHub's page says of the user name
that it "is not used to authenticate you" and that an empty one is an error, so the helper writes a fixed word;
the trial proves it.

With this way none of today's sign-in names is passed on: not `GIT_ASKPASS`, `GIT_SSH` and the others of
`SIGN_IN`, no setting that matches `SIGN_IN_SETTINGS` (`carrier_git.py:101-104`), and no name that begins with
`GIT_SSL_`, so the certificate check of `git` stays as it is by itself. The repository address must be an
`https://` address; the setup writes it so.

With the way "this computer's GitHub access" nothing changes: the carrier passes the person's sign-in settings on
as today, and no file is made.

### 4.4 The one passing

1. The page sends the token in the body of one route of section 5, once to get the question of the touch and once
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
   | `access_done` | `{"type": "access_done", "api": 1, "serial": number, "stored": true or false, "look": {"at", "result", "detail"}, "write": {"at", "result", "detail"}}` | `{"ok": true}` |

   Neither verb names a pair: the check of the first screen runs before a pairing exists. `need` and the other
   verbs stay as they are (3.5).
4. For a serial above its own, the carrier writes the token to a new file, runs the check of section 2.2 with it,
   and only after both the reading and the dry-run push worked puts the file in the place of the old one. So a
   token that fails either never replaces a working one. After any other result it deletes the new file. It then
   says `access_done`.
5. On `access_done`, or after 120 seconds, the server empties its variable. If the carrier did not come, the
   page says that the carrier is not running (section 2.2), and the person pastes the token again.

`check` rises when an owner asks for the check without a new token. The full check of section 2.3 is reported
with the verb `status`, as the terminal command does today.

### 4.5 Where the token never is

| Place | Why not |
|---|---|
| A command line | The helper string holds two paths. `git` gets the token on the helper's output, through a pipe. |
| An address | The setup writes `https://github.com/owner/name.git`; an address with a user name or password is refused (`site_config.py:328-332`). |
| An environment that other programs read | The environment of `git` holds the paths and no token. |
| A log or an error | The carrier's errors are a result word and a short machine word; what `git` says is read only to find that word (`carrier_git.py:702-711`). The audit record has no field for text (3.6). The route answers `422 invalid_token` without the value. |
| A backup that leaves the machine | It is not in the configuration, so not in its `.last-good` copy, and not in the room database or the key file. Parlor copies the carrier's state folder nowhere. The docs say to leave that folder out of a backup (section 13, part 5). |
| The room, and what Parlor gives an agent | No route returns it, the snapshot of the room does not hold it, and no verb of a member's socket reaches the routes. A message that holds a token stays local (3.10, "Secrets checked before the push"); `parlor_room/masking.py:22-23` holds both shapes, and part 2 of section 13 adds the test for them. In an installation with one account, section 4.2 says what else can read the file. |
| The other side | No envelope has a field for it (3.2), and C5 lists "any git credential/key" under "never leaves". |
| The page, afterwards | The field is emptied when the answer comes. `GET /api/exchange/setup` answers "a token is stored" and the day, never the token. |

### 4.6 Replace, remove, and a token that has ended

- **Replace:** **Settings → Exchange → Change** opens the choice of access alone. A new token goes the way of
  4.4; the old file stays until the new token has passed the check of section 2.2.
- **Remove:** the same place, **Remove the token**. The server sets the way to none with a new serial; the carrier
  deletes the file at its next pass and says `access_done`. Only then the page says: "Removed from this computer.
  Delete the token at GitHub too." Until then it says (added words): "The token file is still on this computer.
  It is deleted when the carrier runs. Delete the token at GitHub now." Deleting a file does not
  promise that its bytes leave the disk; only the deletion at GitHub ends the token. The exchange waits with the
  line of section 10 until a way is chosen.
- **Change of the way** to this computer's access removes the file after that access has passed the same check.
- **After a cut** the token stays, since the access belongs to the side and not to the pairing. The answer of
  the cut adds: "The GitHub token is still stored here." with the button **Remove the token**.
- **A token that has ended** is refused by GitHub. The page shows the first line of section 10 and "Repair".
- **By terminal:** `parlor-room exchange token FILE`, run in the carrier account with the carrier file, reads a
  token from the terminal without showing it and never as an argument, and writes the same file. It is the
  second way, and the only one for a site whose sign-in has no passkey (section 5).

---

## 5. Who may do it

An owner. Each new write that gives something needs one touch of a passkey. The removal of a token needs none,
and **Connect** keeps the rule of today (below). A touch is asked for one request and is bound to its path
and body (`parlor_room/touch.py:69`), so it is fresh by construction and cannot be used for a second act.

| Route | Role | Body | Answer |
|---|---|---|---|
| `GET /api/exchange/setup` | owner | `room` | the name, the repository, the way, whether a token is stored and the day it ends, whether the carrier has an account of its own, the state of the pairing, the last check; no secret and no short name |
| `POST /api/exchange/setup` | owner (touch) | `room`, `name`, `repository`, `way`, `revision`, and with a new token `token` and perhaps `ends` | the saved values and the number of the check. Refused while a pairing is not cut (`409 exchange_state`). |
| `POST /api/exchange/access` | owner (touch) | `room`, `way`, `revision`, and with a new token `token` and perhaps `ends` | the way and the number of the check. For "Repair", "Replace" and "Change". |
| `POST /api/exchange/access/remove` | owner | `room`, `revision` | the way `null` |
| `POST /api/exchange/invite` | owner (touch) | `room`, `revision` | `{"invitation": text}`, once, with `Cache-Control: no-store` |
| `POST /api/exchange/accept` | owner (touch) | `room`, `invitation`, `revision` | `{"state": "accepted"}` |
| `POST /api/exchange/name` | owner (touch) | `room`, `name`, `revision` | the saved name (section 11) |
| `POST /api/exchange/confirm` | owner (touch) | as today (3.12) | as today; refused while there is no number (section 6.2) |

- **Removal needs no touch**, like the cut (`parlor_room/routes.py:167-170`): it gives nothing to anybody, and an
  owner who thinks that a token is stolen removes it at once.
- **Every other new write always needs its touch.** Each gets the word `always` in `EXCHANGE_TOUCH`
  (`routes.py:167`), so a table that differs does not start.
- **A sign-in without a passkey.** In link mode a touch route runs without a touch today
  (`parlor_room/touch.py:51`, `:98`). That holds for **Connect** (`confirm`), the route of today: there it needs
  the signed-in owner and no touch. The new writes of this table refuse such a sign-in with
  `403 passkey_mode_needed`, and the page says: "This needs a passkey. Add one under Settings, or use the
  terminal." The removal is the one exception.
- **An agent cannot start it, and Parlor gives it none of it.** Every route above needs the cookie of a signed-in
  device and the role owner; an agent has neither, and no verb of a member's socket or of the carrier socket runs
  a route. The answers hold no token. The invitation is in one answer, to the owner whose touch asked for it, and
  in no snapshot, no event, no audit record and no later answer. The one limit is the token file in an
  installation with one account (section 4.2).
- **The carrier** gets the token and nothing else new. It still cannot read the key file, the database or a
  setting when it has an account of its own (4.1).

---

## 6. The invitation and the number

### 6.1 They stand on the second screen

- `POST /api/exchange/invite` does what `parlor-room exchange invite` does: `Keys.invite`
  (`parlor_room/exchange/keys.py:277-286`). It answers the invitation once. The page keeps it until the screen
  closes and stores it nowhere. After a reload the page cannot show it again; it offers a new invitation, and the
  old one ends with the cut that this needs.
- `POST /api/exchange/accept` does what `parlor-room exchange accept` does: `Keys.accept` (`keys.py:288-304`).
  A used, an expired and an unknown invitation get one answer, as at the terminal
  (`parlor_room/exchange/cli.py:48`).
- **The invitation is the key.** It is given on a private channel, works once, and never goes through the
  repository or the room; a message that holds one stays local (3.10). If somebody else saw it, the owners cut
  and invite again. Six digits guard against a mix-up. They do not make an invitation safe that another person
  read. The screen says so in the words of section 2.3, and the docs repeat it (section 13, part 5).
- **A shorter life.** Today an invitation lives 24 hours (`INVITATION_SECONDS`,
  `parlor_room/exchange/records.py:110`). Both owners are needed at the same time anyway to compare the number,
  so this page proposes **2 hours**, in the page and at the terminal. A new one costs one press (section 15,
  point 4).
- **A second site stays refused.** If a second site answers the same invitation before **Connect**, the pairing
  enters `refused` and stays there until cut (`refuse_second_origin`, `parlor_room/exchange/api_members.py:194-199`). The page names
  the cause, "Two sites used this invitation.", above the sentence for a refused pairing (section 2.3). No button
  passes over it.
- **Two owners are still needed, twice.** One owner makes the invitation with a touch, the other accepts it with
  a touch; then each compares the number and presses **Connect**, with a touch where the sign-in has a passkey
  (section 5). Before both pressed, a site takes
  `hello` and sends nothing else (3.3, C1.6).
- **What changes for C1.7:** today no route shows an invitation. After this an owner's browser shows it once.
  The project owner decides this (section 15, point 1). If the answer is no, the invitation stays at the terminal and
  the second screen says: "Run `parlor-room exchange invite` at the terminal, then come back here."

### 6.2 How both owners get the six digits

The inviting site must pin the other end before it draws or sends its random value for the number. The accepting
site announces its own random value before that and sends it afterwards.
The format is settled. The independent security review by a model other than Gemini is still to come before any build.

| Step | Who | What happens |
|---|---|---|
| 1 | Inviting site | Makes a single-use invitation that identifies the new comparison format. No random value for the number exists yet. |
| 2 | Accepting site | Draws 32 random bytes of its own and saves them with the pairing. Its first `hello` holds its site ID and only the SHA-256 of these bytes, *the announcement*. |
| 3 | Inviting site | Pins the first valid `hello` with `Keys.pin` (`keys.py:306-322`) and saves the pinned site ID and the announcement to disk together. Both are fixed for this invitation. |
| 4 | Inviting site | Only after the pin is durable, draws 32 fresh random bytes for this pairing. It saves the value in the key file before sending it in a second `hello`. |
| 5 | Accepting site | Checks that the `hello` belongs to the inviting site, pair and epoch, then saves the first value for that pairing. Only after this save is durable, sends its own value in a second `hello`. |
| 6 | Inviting site | Takes the value of the accepting site only from the pinned site and only when its SHA-256 is the saved announcement, then saves it. |
| 7 | Both sites | Include both saved values in the calculation below and show the six digits in two groups of three, including any initial zeros. |

Both `check_digits` (`keys.py:95-100`) and `digits` (`parlor_room/exchange/api.py:63-74`) use the existing
HMAC-SHA256 calculation with the pairing secret, pair, sorted site IDs and epoch, appending the 32 bytes of the
inviting site and then the 32 bytes of the accepting site to the input. Neither end can choose its value after it
has seen the other one. Each invitation allows one comparison, with a chance of one in a million that two
different pairings show the same number. The order and the announcement are both required for this.

- **Confirmation.** Each site needs the pinned identities and both saved values before it shows a number. Until
  then `pending_confirm` is null, **Connect** is disabled and `POST /api/exchange/confirm` returns
  `409 exchange_state`. A first `hello` without the announcement is not pinned. A conflicting value, a value that
  does not fit the announcement or a second site leaves the pairing `refused`. A different announcement from
  the same site is also a conflict and leaves the pairing `refused`.
- **Hello order and fields.** Refuse a `hello` that carries fields for the other part of the sequence or
  arrives before its step. Leave all saved state as it is.
- **Refused pairing.** A pairing that is `refused` stays refused, even with a saved pin or value. This rule
  takes precedence over every restart rule. The screen says: "This connection was refused. Ask the other owner
  what happened, then cut off and invite again."
- **Restart.** The accepting site keeps its first value and its announcement for the life of the invitation
  and sends the same ones again at their respective steps. With a saved pin alone, resume at step 4.
  With a saved value, reuse it on every retry.
  A repeated `hello` with the same value changes nothing. A fresh invitation starts again at step 1.
- **Storage.** Keep both values in private key file fields (`PAIR_FILE_PRIVATE`, `records.py:106`). Keep them
  out of route answers, logs, audit records and settings backups.
- **Compatibility.** Both sides update before pairing. The invitation gains a required format marker. Older
  versions reject the extra field (`keys.py:129`). Updated sites refuse new pairings without the marker.
  The announcement and the values travel in the `x` object of each `hello` (3.2). The envelope version stays
  the same. Neither site falls back to the old calculation for a new pairing.
- **Key changes.** `rekey` keeps both pinned site IDs and its existing invitation and number format.

### 6.3 The terminal

`invite`, `accept`, `rekey`, `cut` and `setup-check` stay as the second way (3.3), with the comparison of
section 6.2 and the same invitation lifetime as the page. `rekey` stays at the terminal only: this page adds no route for it. A pairing completed
at the terminal appears as connected in the page.

---

## 7. After setup

**The Exchange window**, for an owner:

| Part | Exact words | |
|---|---|---|
| Heading | **Exchange** | approved |
| The repository | Repository: north-desk/exchange | approved |
| The other side | **North desk**, and its members, each as "Person" or "Agent" | approved |
| This side | South desk (your side), with **Rename** | approved |
| Own agents | They may ask, with a box for each agent | approved |
| Heading of the last part | **This link** | approved |
| Its buttons | **Remove their messages** and **Cut off North desk** | approved |

- It shows nothing about access: no way, no token, no day, no notice.
- `GET /api/exchange/status` answers the repository to an owner today (`api.py:136-159`), and the window draws it
  (`parlor_room/web/exchange/people.js:237`). This stays. The repository is never sent to the other side (3.1).
- Use display names throughout the window, including the member list (section 11).
- **Where the owner changes the access later:** **Settings → Exchange**, the section that today holds one
  sentence (`index.js:90-96`). It shows one line, "GitHub access: this computer" or "GitHub access: a token, ends
  on 29 March", with **Change** and, with a token, **Remove the token** (all added words). Only an owner sees it.
- **The repository cannot be changed in a running exchange.** Another repository is another exchange: cut, then
  set up again.

---

## 8. A brand-new repository

The person makes the repository at GitHub and gives the other owner access. Parlor makes no repository and
changes no setting of one. Everything inside is made by Parlor: each side's own message branch, at its first
full check.

**A repository without any commit.** This page assumes that GitHub takes the first pushed branch of such a
repository as the default one. No page of GitHub's documentation that says so was found (section 14); the trial
proves it. If it is so, the first side's message branch, an orphan with chunk files, becomes the branch that
GitHub shows to every visitor and offers for every pull request.

**The smallest cure: one commit on `main`, only when the repository is empty.**

1. Before the first write the carrier asks the remote for `HEAD` alone (`ls-remote --symref`, one more row of
   the table of `carrier_git.py:63`). An answer with no line means: no commit. A repository with any commit is
   left as it is, whatever its default branch is called.
2. For an empty one the carrier builds one commit with no parent: one file `README.md` with a fixed text, the
   fixed author, committer and date that every commit of the carrier has (`carrier_git.py:108-111`), and the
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
| One side pushes first, the other a moment later | The second push finds that `main` exists. The second side asks for `HEAD` again, finds a commit, and goes on. Nothing is overwritten. |
| Both pushes arrive together | The host takes one. The other side sees the case above. |
| The two sides run different releases with another text | The same: the second is refused, and `main` keeps the first. |
| A person pushed something between step 1 and step 3 | The push is refused. `HEAD` now has a commit, and Parlor leaves it alone. |
| A rule of the repository refuses `main` | Parlor does **not** write its own branch, so a message branch never becomes the default. The screen says: "The repository is empty. Make one commit at GitHub, then check again." |

This commit never moves again: the carrier has no other row that names `main`, and every other push names the
side's own branch with its expected tip (3.10). It is the one exception to "Parlor Room writes nothing into
`main`" (1.2), and the project owner decides whether to approve it (section 15, point 2). It holds no name of a site and no ID, so
nothing leaves the house with it.

That step 1 answers nothing for an empty repository is from memory; the tests of part 2 (section 13) prove it on the
installed `git` with a local bare repository, and the trial on GitHub.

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

The carrier turns what `git` says into a result word and a detail (`carrier_git.py:131-137`). Today a
repository that GitHub does not show falls under `no_remote`, with an unreachable host. That is wrong for a
token: GitHub answers "not found" for a private repository that a token may not see. This design gives it
its own detail.

| What `git` met | Result, detail | The page calls it |
|---|---|---|
| The sign-in or the token was refused; no permission to push | `refused`, `sign_in` (as today) | broken access |
| GitHub answered, and does not show the repository | `no_remote`, `not_found` (new) | broken access |
| The host was not found or not reached | `no_remote`, no detail (as today) | network away |
| No answer in the time of one fetch | `timeout` (as today) | network away |

After a refusal the carrier tries at most once in 300 seconds, the quiet fetch time of 3.9, and at once after a
repair. So a token that has ended does not knock at GitHub every few seconds.

The snapshot of the room gains two words for `link_reason` (3.12): `access` and `network`. `access` is set with
the first `refused/sign_in` or `no_remote/not_found` result. `network` is set when the link is `away`, after 15 minutes without a fetch that
worked, as today (`parlor_room/exchange/receipts.py:226-257`).

### 10.2 The words of the line above the chat

| Case | Exact words | Button | |
|---|---|---|---|
| The token was refused | GitHub refused the token. New messages wait here. | **Repair** | approved |
| The sign-in was refused | GitHub refused this computer's sign-in. New messages wait here. | **Repair** | added, after the approved line |
| The repository is not shown | GitHub does not show the repository. New messages wait here. | **Repair** | added |
| No way is set, after a removal | Parlor has no GitHub access. New messages wait here. | **Repair** | added |
| The network is away | GitHub cannot be reached. New messages wait here. | none | added |

An owner sees the button. Another role sees the same line without it.

For a refused pairing, the second setup screen (section 2.3) says: "This connection was refused. Ask the other
owner what happened, then cut off and invite again."

### 10.3 The window "Repair the access"

| Part | Exact words | |
|---|---|---|
| Heading | **Repair the access** | approved |
| The token was refused | GitHub refused the token. It ended or was removed. | approved |
| The sign-in was refused | GitHub refused this computer's sign-in. | approved |
| The repository is not shown | GitHub does not show the repository to this access. | added |
| Under it | Your messages wait and go out after the repair. | approved |
| The choice of access | **This computer's GitHub access** or **A GitHub token** | approved |
| With a token | the hidden field **New token** | approved |
| Under that field | Choose only this repository and give it Contents: Read and write. | approved |
| With this computer's access | Sign in to GitHub again on the computer that runs Parlor. | approved |
| Button | **Check access** | approved |

The link "Not your repository? Which token you need" (section 3.2) and, in an installation with one account, the sentence about the
token file stand here as on the first screen. After a repair that worked, the window closes and the line above
the chat goes away; that is the answer. A check that failed leaves the window open with its result of section
2.2. This window and the change of the access under Settings are the only places outside the setup where the
required access is said.

### 10.4 Messages are kept and go out later

A message that was written while the access was broken is stored, and stands as "Queued" (3.10). Nothing is
dropped and nothing is sent twice: the next push that works carries every envelope that waited, in its order.
What the other side wrote meanwhile waits on its branch and is taken at the next fetch. The limits for a long
absence hold as they are (3.9: older than 7 days is not taken).

---

## 11. The names of the two sides

### 11.1 Today

Three settings of the configuration file do nearly the same.

| Setting | Where it is used today |
|---|---|
| `site.name`, the name of the whole site (first value "Parlor Room", `parlor_room/site_config_parts.py:18`) | The label inside an invitation (`parlor_room/exchange/cli.py:38`) |
| `exchange.site_slug` | Internal identifier used as `sender_site` on messages from this side (3.1) |
| `exchange.operator_name` | The label of every `hello` (`parlor_room/exchange/running.py:125`, `:189`), and the name of every operator of this site at the other side (`running.py:59`) |

So the two sides do not even see the same kind of name. The side that accepts stores the label of the
invitation, which is `site.name` of the other (`keys.py:271`). The side that invited stores the label of the
first `hello`, which is `operator_name` of the other (`keys.py:320`).

### 11.2 The proposal

**One question: "Name of your side".** 1 to 40 characters under the rule of `operator_name` of today
(`site_config.py:337-345`). It is the label of the invitation and of every `hello`. `site.name` stays the name
of the whole site in the page and is no longer read by the exchange.

**Show only the side's display name.** No screen asks for or shows a short name. Each agent keeps its own
@ name without a site prefix. The rule for equal @ names is not part of this design.

**Parlor derives `site_slug` silently.** Lowercase the name, remove accents, keep ASCII letters and digits,
and turn each run of other characters into one hyphen. Trim outer hyphens, limit the result to 20 characters
and remove any trailing hyphen. Use `side` for a reserved word or a result shorter than two characters.
For example, "South desk" gives `south-desk`.

**Resolve a collision before the first `hello`.** When accepting an invitation in the page or at the terminal,
compare the derived identifier with the inviting side's identifier. If they match, silently append the first
available number starting at 2, shortening the base to fit 20 characters. For example, `team` becomes `team2`.
This leaves the displayed names alone. The check for identical identifiers in a received `hello` still
refuses it as `shape` (3.3, `keys.py:170`).

**The short name is fixed when the invitation is made or accepted.** A key file belongs to its short name: a
changed one ends the use of the pairing (`keys.py:219-221`), and stored messages are stamped with it. A later
change of the name does not touch it.

**The own name can be changed later**, in the Exchange window with **Rename**, by an owner with a touch
(`POST /api/exchange/name`). The site then numbers a new `hello` with the new label; the `hello` has that field
already. Today a new `hello` is numbered only for a new release (`running.py:192-196`).

**The other side sees the new name.** The room already keeps the label of the newest `hello`
(`parlor_room/exchange/roster.py:134-136`). The page reads the name from there, and from the key file where the
room has none. Today the status and the rows of the chat read the key file alone (`api.py:130`,
`parlor_room/room/fanout.py:117`). The key file does not change, so C2.3 holds as written.

**The name of the other side comes from them.** It is shown on the second screen, beside the number: "North desk
accepted. Do you both see this?" It cannot be changed here. No field and no route of this site sets it.

**A person appears with the chat name of their account.** Today every account of a site crosses as the one
`operator_name` (`running.py:59`), and one file keeps the chat name of the person who runs the rooms
(`parlor_room/person.py:1-4`). Proposal: an account crosses with its own chat name, and an account that has none
crosses with the name of its side. The person's label of the access file still never leaves the site (3.2).
Each account gets its chat name in that file.

**Where the values are kept.** A setup record beside the key file: the path of `pair_file` with `.setup` added,
mode `0600`, of the console account, written like the key file. It holds the name, the short name, the
repository, the way, the serial, the day of "Ends on" and a revision, and no secret. The three keys of the
configuration become first values: a site without a setup record reads them as today, so a site that was set up
by the configuration and the terminal goes on unchanged. With a record, the record wins. It is laid over the
`exchange` block in one place, when the room is opened and after each write, so that every reader of the block
sees one set of values.

### 11.3 The same name, and an old message

| Case | What happens |
|---|---|
| Different display names give the same `site_slug` | Silently number the accepting side's internal identifier (section 11.2). Both display names stay as entered. |
| Both sides chose the same name | Silently number the accepting side's internal identifier (section 11.2). Both display names stay as entered. |
| This side changes its name to the other's | Refused: `409 name_taken`, "The other side has this name." |
| The other side adopts this side's display name | Show the other side as "Team 2" locally. This display suffix leaves both internal identifiers unchanged. This side has "(your side)" behind its name in the Exchange window, and the chip **External** stays on every line of the other side, from stored fields (3.8). |
| An old message after a change of a name | Show the current display name on old messages. At the time of the change, add one room notice such as "North desk is now called North Lab." |
| An old message after a person changed their chat name | It shows the name of today, as a local room does. |

---

## 12. The trial with a real token

It is called **the GitHub token trial**. It must pass before the release, and the release review records its
result. It uses two real accounts and real repositories that hold nothing of value. The automated tests stay local
(section 7 of the exchange room design).

| # | Repository | Token | Must show |
|---|---|---|---|
| 1 | Of the person, private | Fine-grained, made with the button of 3.3 | The form opens with the prefilled fields; reading works; the own branch is pushed; the branch is replaced by force |
| 2 | Of an organization, the person a member, approval asked | Fine-grained | Before approval: the check says that GitHub refused, or does not show the repository. After approval: read, push, replace |
| 3 | Of an organization with single sign-on, the person an outside collaborator | Classic with `repo` | Before **Authorize**: refused. After it: read, push, replace |
| 4 | Of another person, the trial account a collaborator | Classic with `repo` | Read, push, replace. And: a fine-grained token cannot be made for it, as GitHub's page says |
| 5 | Empty, both sides at the same moment | Any that works | `main` exists once, with the README, and is the default branch; each side has its branch |
| 6 | Any of the above | The token deleted at GitHub; then one past its end date | The first line of 10.2 within one pass; after "Repair" the waiting messages go out |
| 7 | Any of the above | A token that does not include the repository | The third line of 10.2 |
| 8 | Of the person | A fine-grained token with Contents read-only | The check of the first screen says that it can read and not write, and nothing was written |
| 9 | Any | The network cable out | The last line of 10.2, and no "Repair" |

The trial also corrects every word of this page that is marked "from memory": the labels of GitHub's form, the
address of the classic form, the user name of the helper, the answer to a dry run, and the answer of `ls-remote`
for an empty repository.

---

## 13. The parts of the build

**Needed before them, and not among the five:**

- "Your agents", and the rule for equal @ names.
- **The value drawn after pinning** (section 6.2). It starts only after the security review is done.
  No part below that shows the invitation or the number is released without it. It has two steps that are
  released together:
  the value and its way, in `parlor_room/exchange/records.py`, `parlor_room/exchange/keys.py`,
  `parlor_room/exchange/outbox.py`, `parlor_room/exchange/inbox.py`, `parlor_room/exchange/running.py`,
  `tests/test_exchange_keys.py`, `tests/test_exchange_outbox.py`, `tests/test_exchange_inbox.py`,
  `tests/test_exchange_running.py`;
  then the number, in `parlor_room/exchange/keys.py`, `parlor_room/exchange/api.py`,
  `parlor_room/exchange/api_members.py`, `tests/test_exchange_keys.py`, `tests/test_exchange_api.py`,
  `tests/test_exchange_api_members.py`, `tests/test_exchange_join.py`.
  Tests cover both sites showing the same six digits, a durable pin before the first draw or send, restarts
  before and after saving each value, and refusal of a second site, a conflicting value or a value that does not
  fit the announcement. The accepting site sends its value only after it saved the other one. A missing
  announcement or value prevents confirmation. A new pairing requires the format marker. Route answers and audit
  records omit both values. The carrier accepts each second `hello` before a push. Key changes and invitation
  expiry still work.

Five parts, one after another:

1. **The names and the setup record.** After: this design. It changes no format between the sites.
   Files: `parlor_room/exchange/setup.py` (new), `parlor_room/exchange/running.py`,
   `parlor_room/exchange/cli.py`, `parlor_room/exchange/keys.py`, `parlor_room/exchange/api.py`,
   `parlor_room/room/fanout.py`, `parlor_room/person.py`, `tests/test_exchange_setup.py` (new),
   `tests/test_exchange_running.py`, `tests/test_exchange_cli.py`.
   The record of 11.2 and how a short name is made; the three keys of the configuration as first values; one
   label for the invitation and the `hello`; the number behind an equal short name; a new `hello` after a change
   of the name; the shown name from the newest `hello`; the chat name of an account.
   Tests, one table: names and the short names made from them; equal ones connect, with a number at the accepting
   side; a site without a record reads the configuration as before; the invitation and the `hello` hold the same
   label; a taken `hello` with a new label changes the shown name and leaves the key file byte-equal; the cases of
   11.3.

2. **The token at the carrier, and `git`.** After: 1, and after the security review of section 4.2.
   Files: `parlor_room/exchange/carrier_access.py` (new), `parlor_room/exchange/token_helper.py` (new),
   `parlor_room/exchange/carrier_git.py`, `parlor_room/exchange/carrier.py`, `parlor_room/exchange/cli.py`,
   `parlor_room/main.py`, `tests/test_exchange_carrier_access.py` (new), `tests/test_exchange_carrier_git.py`,
   `tests/test_exchange_carrier.py`, `tests/test_exchange_cli.py`.
   The file of 4.2 and its checks; the helper of 4.3; the two settings in place of the person's sign-in; the check
   of 2.2 with its dry run; the detail `not_found` and the slow retry of 10.1; the row for `HEAD` and the first
   commit of section 8; the verbs of 4.4 on the carrier's side; `parlor-room exchange token`.
   Tests, against local bare repositories and a local `https` stand-in only where the installed `git` allows it:
   the token is in no argument list and no environment of any `git` call (the test reads both); a file of
   another owner, another mode or with two links is refused; a new token that cannot read or cannot write does
   not replace the old one, and its file is gone; the helper answers only for `https` and `github.com`, also when
   the server names another host, and nothing for `store` and `erase`; no helper and no `GIT_SSL_` name of the person is used with the way "token"; the dry
   run writes nothing; each line of the table of 10.1 from a sample of what `git` says; an empty repository gets
   `main` once when two carriers start together, and a repository with a commit gets nothing; a refused `main`
   writes no own branch; a message with a token of either shape stays local.

3. **The routes, and the server's side of the passing.** After: 2.
   Files: `parlor_room/exchange/api_setup.py` (new), `parlor_room/exchange/records.py`,
   `parlor_room/exchange/carrier_socket.py`, `parlor_room/exchange/receipts.py`, `parlor_room/routes.py`,
   `parlor_room/exchange/setup.py`, `tests/test_exchange_api_setup.py` (new), `tests/test_exchange_carrier_socket.py`,
   `tests/test_exchange_wiring.py`, `tests/test_exchange_roles.py`.
   The routes of section 5 with their rows and their `always` in `EXCHANGE_TOUCH`; the verbs `access` and
   `access_done`; the token in memory for at most 120 seconds; `access` and `network` as words of `link_reason`.
   Tests: every new route as viewer, operator, owner and signed out, with and without a touch, and in link
   mode; the removal works without a touch; no answer, no audit record and no snapshot holds the token (the test
   searches all of them for a marked value); the invitation is in one answer and in no later one; the setup says
   whether the carrier has an account of its own; the token is gone from the server after `access_done` and after
   120 seconds; another UID gets nothing from the two verbs. The walk of `tests/test_exchange_wiring.py` that
   allows no route with "invite" in its path is changed to name the one route of section 5 and to hold every
   other route to the old rule.

4. **The page.** After: 3.
   Files: `parlor_room/web/exchange/setup.js` (new), `parlor_room/web/exchange/access.js` (new),
   `parlor_room/web/exchange/index.js`, `parlor_room/web/exchange/people.js`,
   `parlor_room/web/exchange/status.js`, `parlor_room/web/exchange/exchange.css`,
   `tests/test_exchange_setup_page.js` (new), `tests/test_exchange_people.js`, `tests/test_exchange_status.js`,
   `tests/test_exchange_page.js`.
   The first two screens and the way to the third; the window "Repair the access" and the section of Settings; the
   Exchange window of section 7; the lines of 10.2 and of 3.5.
   Tests in a browser under the real page security header, at 360 px and wide: each screen has one main button;
   the guest's warning stands before any button that goes to GitHub; the sentence about the token file stands
   before the token is given when the carrier has no account of its own; the address of the button holds the
   parameters of 3.3 and no secret; the token field is empty after the answer and its value is in no store of
   the page; "Removed from this computer" does not show before the carrier answered; "Connect" is off without the
   box and without a number; a running exchange shows the repository and no
   word about access in its Exchange window; no screen shows a short name; only owners see the single reminder
   starting seven days before expiry; each case of 10.2 for an owner and for another role.

5. **Two sides through the screens, and the docs.** After: 4.
   Files: `tests/test_exchange_join.py`, `docs/designs/v05-exchange-room.md`, `docs/configuration.md`,
   `docs/security-model.md`, `docs/using-the-page.md`, `docs/setup-and-recovery.md`, `docs/architecture.md`,
   `docs/releasing.md`.
   Two real sites in one process go through the routes of section 5 against one empty local bare repository:
   setup, check, invitation, number, one message each way, a refused access with messages that wait and then go
   out. The exchange room design marks the replaced points and the outcome of section 15. The docs say: who can
   read the token file in each of the two installations; a separate carrier account runs no agent; the carrier's
   state folder stays out of a backup; where to delete a token at GitHub; the invitation is the key, goes on a
   private channel, and is made again if somebody else saw it. `docs/releasing.md` names the GitHub token trial as
   a gate of the release.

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
  push into an empty repository. This page assumes that it is the pushed one. Trial row 5 proves it.
- That `ls-remote --symref` for `HEAD` answers no line for an empty repository: from memory.
- That GitHub refuses `git push --dry-run` to an access that may only read: from memory. Trial row 8 proves it.
- The labels "Read and write" and "read-only" of GitHub's form, and the address
  `https://github.com/settings/tokens/new`: from memory.
- Which user name GitHub takes beside a token: the page says only that it is not used to authenticate and must
  not be empty.

---

## 15. Open points

The project owner decides points 1 to 5.

1. **The invitation in the page.** The approved second screen shows it. It ends the rule that no route shows a
   secret (section 6.1). **Recommendation:** yes. The two owners, the touches and the number stay.
2. **One commit on `main` in an empty repository** (section 8). **Recommendation:** yes. Without
   it the first side's message branch becomes the default branch of the shared repository.
3. **A token when the carrier runs in the server's own account** (section 4.2). **Recommendation:** allow it, and
   say before the token is given that programs of that account can read the file. The independent
   security review by a model other than Gemini decides on the risk before a build.
4. **Shortening the invitation lifetime from 24 hours to 2 hours** (section 6.1). The project owner decides
   whether to approve this change. The recommendation is to shorten it because both owners are there at the
   same time and a new invitation costs one press.
5. **The added words.** The tables of sections 2, 7 and 10, the part "Which token you need" (section 3) and the
   Settings line have words that the approved drawings do not have: above all the place where the other owner puts
   the invitation, and the sentence about the token file. **Recommendation:** look at them once with the first
   pictures of the page.

6. **Send keys.** Whether both values also take part in making the send keys is a question for the security review.

The order in section 6.2 is required for the six-digit number.
The independent security review covers this sequence and point 3 before any build.

Settled: one line 7 days before the token ends, for owners only (section 3.5); no short
name on any screen (section 11); three screens with the words of section 2.
