# Design: sign-in with passkeys (release 0.4.0)

Today a browser gets in with a one-use link from the terminal and keeps a cookie for 30 days; whoever holds that
cookie holds the site. This design puts a passkey in front: the person's own device proves who signs in, with a
finger, a face or its PIN. It builds on [card-172](card-172.md) (accounts, roles, devices) and changes its section 4.
Marks: **[spec]** read in W3C Web Authentication Level 3 on 2026-12-22; **[NOT VERIFIED: Tn]** not read there or not
known, try `Tn` of section 12 settles it; **[code]** read in this repository. No code comes with this page.

## 1. Summary of decisions

1. **A passkey is the only way to sign in** on a site that can have one. The one-use link from the terminal stays,
   and does one thing: it lets a browser make the first passkey of an account. After that the link is dead.
2. **The server's terminal is the only way back.** A lost phone, a lost passkey, a locked-out owner: `parlor-room key`.
   No mail, no recovery codes, no question, no second secret.
3. **A session lasts 30 days on a device.** A normal message never asks for the finger. Giving power does: "Allow" of
   an agent, people and roles, a new device. One touch covers five minutes of such work.
4. **No outside package.** The server gives the signature check to the system's `openssl` program, behind one
   function, for ES256 and RS256 only. Every doubt there means "not signed in" (section 6).
5. **A passkey needs a name.** `http://localhost` works with no certificate. A real name needs HTTPS with a trusted
   certificate. A bare IP address cannot have a passkey at all [spec 5.1.3]. Where a passkey cannot be, the link
   sign-in of v0.3 stays, with one line that says what is missing (section 5).
6. **The update locks nobody out.** Each person makes a passkey once. Until an account has its first passkey, its old
   sign-in and the terminal's link still open the door to "Make a passkey" and to nothing else (section 9).

## 2. The first device

1. `parlor-room setup` and `parlor-room key` print a one-use link as today, now with the name `localhost`. It lives
   ten minutes.
2. The page behind the link shows the site's name, "Make a passkey for this site" and one button. A look uses nothing.
3. The press asks the server for the options (`POST /api/passkey/options` with the link's key). The server makes a
   challenge of 32 random bytes that belongs to this link, and uses nothing up.
4. The browser asks for the finger and makes the passkey; the page sends it (`POST /api/passkey/register`).
5. Under the access lock the server checks the result (section 7), stores the public key, **ends the link** and gives
   the cookie of a signed-in device. Two browsers with one link have one winner.

A person who stops at step 4 opens the same link again inside its ten minutes. The options ask for a passkey that the
device can find by itself (`residentKey: "required"` [spec 5.4.6]), for the finger (`userVerification: "required"`)
and for no attestation. The user handle is the account's random ID: it holds nothing about the person [spec 5.4.3].

## 3. The next devices

| The person has | What happens | What we build |
|---|---|---|
| A passkey that syncs (the phone's and the laptop's keychain are one) | The new device shows "Sign in", the system offers the passkey, one touch | Nothing: sign-in asks for any passkey of this site (`allowCredentials` empty [spec 5.5]) |
| A phone with the passkey, and a computer without | The computer's browser offers "Use a phone": it shows its own code, the phone scans it | Nothing. The browser and the phone do it; whether the person's pair can is theirs to try |
| A device that shares nothing | On a signed-in device: Settings → Devices → **Add a device**, a touch, then a code to scan and the same link as text. The new device opens it and makes its own passkey, as in section 2 | `POST /api/devices/link`: a one-use link for the caller's own account, ten minutes, only after a fresh touch |

"Add a device" makes a link for the caller's own account, after the fresh touch, with an audit record. **An owner
makes the link for a new person the same way:** Settings → People → the account → "Make a sign-in link", a touch, the
link once on the screen (`POST /api/accounts/link`). So card-172's rule changes: the terminal is no longer the only
place that makes a link, and no link is made without a touch or a terminal. An account holds at most 8 passkeys; the
page lists each with a name that the person can change, the day of the last use, and "syncs" where the device said
so (flags BE and BS [spec 6.1]).

## 4. The lost phone, and every other way out

| Case | The way |
|---|---|
| A lost or stolen device, and another device is signed in | Settings → Devices → remove that passkey, with a touch. Its sessions end at once |
| A lost device, and no other is signed in | At the server's terminal: `parlor-room key` (with `--account ID` when there are more owners). It removes that account's passkeys, sessions and links, and prints one link. The person makes a new passkey |
| A person who is not an owner is locked out | An owner runs `parlor-room key --account ID` at the terminal |
| The site's name changes | Every passkey belongs to the old name and is dead. `doctor` says so before the change; then `parlor-room key` for each person |
| Nobody can reach the terminal | There is no way in. This is the design, and the security page says it in one sentence |

`key` asks first: `This removes Robin's 2 passkeys and signs Robin out everywhere. Go on? [y/N]`. The page has no
"forgot" link; a signed-out browser sees the terminal's command under the button (section 11).

## 5. The name, HTTPS, and a site without a certificate

A passkey belongs to a name, the RP ID. The browser gives one only when the page's host is a domain name, and the RP
ID must be that host or a suffix of it [spec 5.1.3 step 7, 5.11]. The browser offers passkeys only on a page that it
holds for secure **[NOT VERIFIED: T1]**: HTTPS with a certificate that it trusts, or `http://localhost`.

| The site is reached as | Passkeys | What the program does |
|---|---|---|
| `http://localhost:8447`, on the same computer or through `ssh -L` | Yes, with no certificate | The default. Setup writes `localhost:8447` into `hosts` beside `127.0.0.1:8447`, and every link that it prints uses `localhost` |
| `https://parlor.example.net`, a real name with a trusted certificate in front | Yes | The new key `sign_in.name` holds the name; it must be one of `hosts` or a suffix |
| `http://127.0.0.1:8447`, or any bare IP address, with or without HTTPS | No, never | The page sends the browser to the same page at `localhost` when the server is on this computer. Else it shows: "Passkeys need a name. Open this site as …" |
| A name with a certificate that the browser does not trust, or a name over plain HTTP | No | The link sign-in stays. Settings and `doctor` say: `Passkeys are off: this site has no name that a passkey can use (HTTPS with a trusted certificate, or localhost)` |
| Any of the above, and no usable `openssl` on the server | No | The link sign-in stays. The line is: `Passkeys are off: they need the program openssl, version 1.1.1 or newer, at /usr/bin/openssl` |

**So a small install without a certificate gets passkeys on `localhost`,** where setup puts it; a phone reaches it
through the SSH line of the first-install design. **Where a passkey cannot be, the link stays:** the terminal's link
signs a browser in, as in v0.3, the security page's sentences about a stolen page hold, and one line in Settings and
in `doctor` says what is missing. The server decides this at its start and prints it. It never goes back for an
account that has a passkey: that account signs in with it or not at all, and `key` is its way out. A passkey for
`localhost` is shared by every program that serves under that name on the computer. Such a program gains nothing from
a touch: the signed data holds the origin with its port, and the server refuses every origin but its own.

## 6. The signature check: `openssl` behind one function

Python's standard library has hashes and no public-key check. Three ways were weighed:

| | Code of our own | The package `cryptography` | The system's `openssl` program |
|---|---|---|---|
| What it costs the person | Nothing | A `pip install` with a compiled part before the first start; the ten minutes of the first install do not hold | Nothing on most systems; one more thing that `doctor` checks |
| Who wrote and read the code | We would: about 300 lines of arithmetic | Many people, for years | Many people, for years |
| What can go wrong | A fault in our arithmetic takes a false signature for a true one, and that is the whole door | A bad release or a taken-over package runs inside the server | A child process for each sign-in; a wrong program in its place; an answer that is read too kindly |

**Decision: the `openssl` program.** Many people read its arithmetic; few would read ours. These rules keep the
child process from being a new door:

- **One file, one function:** `parlor_room/passkey_verify.py`, `verify(algorithm, public_key, data, signature)`. It
  gives true or false and raises nothing to its caller.
- **A fixed absolute path and a fixed argument list.** The path is `/usr/bin/openssl`, or the absolute path in the
  new key `sign_in.openssl`; never a name that the `PATH` resolves. The file and its folders belong to root and no
  other account can write them, else passkeys are off. No shell, an empty environment, the working folder `/`.
- **No input on a command line.** The data goes to standard input. The key (built by us as a DER public key from the
  stored numbers) and the signature go through two pipes that the child inherits **[NOT VERIFIED: T5]**; else through
  two files in a new folder with mode 0700 that the call removes.
- **A time limit of 5 seconds,** then the child is killed.
- **Every doubt is "no".** True needs all of: exit status 0, the exact answer `Verified OK`, nothing on standard
  error. A missing program, a version older than 1.1.1, a time-out, a signal, any other output, any exception: false,
  "not signed in", and an audit record with the kind of failure. No path of the code turns a failure into a sign-in.
- **Two algorithms, nothing else:** ES256 (ECDSA on P-256 with SHA-256, signature in ASN.1 DER) and RS256 (RSASSA-
  PKCS1-v1_5 with SHA-256) [spec 6.5.5]. Before the call our code refuses what it can judge itself: a key of
  another type or curve, a compressed point, a modulus outside 2048 to 4096 bits, an even exponent, an ES256
  signature that is not strict DER of two numbers from 1 to n-1.
- **The known vectors run against our function all the same:** Project Wycheproof (`ecdsa_secp256r1_sha256`,
  `rsa_signature_2048`, `3072` and `4096` with SHA-256) and the signature-verification vectors of NIST's CAVP; for
  the small CBOR reader the examples of RFC 8949, appendix A. Every invalid vector must give false. One that the
  installed `openssl` takes for true is a finding: our check before the call gets stricter until it is false.
- **The task is `deep`,** and one of its two reviews comes from a model of another maker than the builder's.

**Where `openssl` is missing or too old,** passkeys are off, the page and `doctor` say the line of section 5, and the
link sign-in stays. When it goes missing later, an account with a passkey cannot sign in until it is back.

## 7. What the server checks

**At registration** [spec 7.1], all under the access lock: the client data has `type` `webauthn.create`; its
challenge is the one that this link got, unused and not older than two minutes; its `origin` is exactly one of the
configured origins of this site, and `crossOrigin` is not true; the first 32 bytes of the authenticator data are the
SHA-256 of `sign_in.name`; the flags UP and UV are set; the algorithm is one of the two; the credential ID is at most
1023 bytes and not yet known; the public key is a well-formed key of its type (section 6). The attestation statement
is not read. The key, its algorithm, the counter, the two backup flags and the account are stored.

**At sign-in** [spec 7.2; the steps after its step 6 are **NOT VERIFIED: T2**]: `type` `webauthn.get`; the challenge
of this try; the origin; the RP ID hash; UP and UV; the credential ID is known, its account is enabled and its
revision is the account's; the user handle, when sent, names the same account; the signature is true over the
authenticator data followed by the SHA-256 of the client data [spec 6.3.3]. Then the counter: when the stored or the
new one is not zero and the new one is not larger, the server refuses and writes an audit record
[spec 6.1.1 names this a sign of a copy, not a proof].

A challenge lives in memory, is used once and belongs to one link or one try. Every refusal is the same `401` body,
as in card-172 4.7, and counts in the same two throttles.

**The access file, version 3** adds one collection to card-172's version 2. Values are invented:

```json
"passkeys": [{"id": "<credential ID>", "account": "a3f09c1d2b7e", "revision": 4, "label": "Phone",
              "algorithm": -7, "key": {"x": "<32 bytes>", "y": "<32 bytes>"}, "count": 0, "syncs": true,
              "made": 1790000000, "last_used_day": "2026-12-22"}]
```

A device record gains `passkey`, the ID of the passkey that made it; removing a passkey ends its devices. A public
key is no secret, but whoever can write the file can add a key, as today a cookie's digest.

## 8. How long a session lasts, and what asks for the finger again

| Event | The finger |
|---|---|
| A message, Stop, an answer to a prompt, a room made or renamed, an agent added to a room, reading anything | Never |
| The cookie is 30 days old, or the server lost it (`key`, a removed passkey, a changed role) | Once, to sign in |
| "Allow" of an agent that wants to join; a power switch turned **on** | Fresh touch |
| People: a new account, a role, a mail grant, enabling; "Add a device"; removing a passkey or another device | Fresh touch |
| A power switch turned off, signing out, revoking one's own device | Never: taking away is always free |

**The fresh touch.** A route that needs it has `fresh` in its row of `routes.PERMISSIONS`. Without it the server
answers `401 touch_needed`; the page asks for the passkey (`POST /api/touch/options`, `/api/touch/verify`, the checks
of section 7) and sends the request again. A true touch marks this device "fresh" for five minutes, in memory, so a
row of five agents costs one touch. The cookie keeps its fixed end after 30 days; then one touch signs in, no link.

## 9. The update to 0.4.0

Nobody has a passkey on the day of the update, and the owner may be far from the terminal.

1. The first start writes version 3 of the access file with no passkey. Accounts, roles, devices and open links stay.
2. **An account with no passkey is "in transition".** Its cookies and its link still count, and they open one thing:
   the page "Make a passkey" and its two routes. Every other route answers `401 passkey_needed`.
3. The person presses the button and makes the passkey. In the same write, that account's old cookies and links end,
   and this browser gets a new session. Every other device of the person signs in with the passkey (section 3).
4. So everybody signs in again once, and the old way in is shut for each account at the moment its new one exists.
5. `parlor-room key` works at every moment, before and after. `doctor` lists the accounts that are still in
   transition; `serve` prints the count at each start.

An account in transition that nobody uses stays open by its old cookie until that cookie's 30 days end; then only
the terminal's link opens it. A site from v0.2 follows card-172 4.6 first (`key` makes the owner account) and is then
in transition. A site where passkeys are off has no transition.

## 10. Which holes this closes

| Open today | After 0.4.0 |
|---|---|
| A stolen cookie (a copied browser profile, a fault of the page) can allow every waiting agent and then write into its terminal | **Closed for "Allow" and for every power:** they need a touch that the thief does not have |
| A stolen cookie can make itself a second way in | **Closed:** a new device and a new passkey need a touch |
| An agent that drives a browser of the same account can press "Allow" for itself | **Closed,** as long as the passkey needs a person: a finger, a face or a PIN that the agent does not know |
| Whoever sees the terminal's link first has the site for 30 days, and nobody notices | **Smaller:** the link makes one passkey and dies; the true owner then cannot use it, runs `key`, and the thief is out |
| A stolen cookie can read everything and send a normal message to an agent that is allowed; text typed into a terminal is a command | **Stays,** by decision: a message never asks for the finger. It ends with the session, the role or `key` |
| A process that runs as the server's account can write the access file or answer an agent's helper in the server's place | **Stays.** No sign-in closes a thief who is already the server |
| A stolen device that is unlocked, or whose PIN the thief knows | **Stays.** The passkey is as strong as the device's own lock |
| A site where passkeys are off | **Nothing closes.** The page and `doctor` say what is missing |

## 11. The screens, in words

**Sign-in.** A quiet page: the word "Parlor Room" (a signed-out browser learns no site name), one wide button
"Sign in with a passkey", and in small letters "Lost your device? Run `parlor-room key` on the computer where Parlor
Room runs." A refusal is one sentence under the button: "That passkey is not known here." or "Too many tries."

**The first passkey.** Behind the link: the site's name, a small picture of a key, "This device will open Parlor Room
with your finger, face or PIN. Nothing leaves this device.", and the button "Make a passkey". After it: "Done. This
link no longer works." In transition one more line on top: "Parlor Room now signs in with passkeys. Make yours once."

**A fresh touch.** No page: the system's sheet, with our line "Confirm it is you to allow Garden."

**Devices.** "Your passkeys", each with its name, "syncs" or "this device only", the last day of use and "Remove".
Under them "Add a device": after the touch, a square code to scan, the link as text with "Copy", and "Works once,
for ten minutes." **The lost phone,** in `docs/sign-in.md`, is three pictures: the terminal with `parlor-room key`
and its question; the printed link; the page "Make a passkey".

## 12. Failure cases and tries

| Case | What happens |
|---|---|
| The browser or the device has no passkeys | The button's place says: "This browser cannot make a passkey. Use a current browser, or sign in on your phone." The link is not used up |
| The page is opened at `127.0.0.1` | It moves to `localhost` (section 5) |
| The last passkey of the last owner is removed | Allowed after a second question that names `parlor-room key`; the last-owner rule guards the account, not the key |
| A security key with no PIN | It cannot give UV; registration says: "This key has no PIN. Set one, or use another device." |
| A counter that goes back | Refused, one audit record, and the Devices page marks the passkey: "Refused on …: its counter went back" |

**Tries,** before tasks S1 and S2, with a scratch site and invented accounts: T1 read in the specification that the
API exists only in a secure context, and try that `http://localhost:PORT` makes and uses a passkey in Chrome, Firefox
and Safari, on a desktop and through `ssh -L` from a phone; T2 read steps 7 and later of section 7.2; T3 which
devices show their own "use a phone" code (section 3); T4 that the page moves from `127.0.0.1` to `localhost` and
keeps the link's key; T5 that `openssl dgst -sha256 -verify` reads a DER key and a signature from inherited pipes.

## 13. Build tasks

In the form of card-172, section 11: one pull request and about 30 minutes each, no two tasks of one step in one
file. Tests use invented data and no real authenticator: a helper makes keys and signatures with the system's
`openssl` and skips where there is none.

**New shared names.** `passkey_verify.verify(algorithm, key, data, signature)`; `passkey.registration(...)` and
`passkey.assertion(...)` give the stored record or raise `Refused`; `access.principal(token)` gains `fresh` and
`transition`; a row of `routes.PERMISSIONS` may hold the word `fresh`.

- S1. **deep: The signature check.** After: this design, T5.
  Files: `parlor_room/passkey_verify.py` (new), `tests/test_passkey_verify.py`, `tests/vectors/` (new, with a
  `README` of sources and licenses), `NOTICE`.
  Section 6 in full. Tests: every vector; a false program in the place of `openssl` that answers `Verified OK` late,
  on standard error, with status 1, with spare output, or never; a missing and an old program; a path that another
  account can write; no argument holds a byte of the input; each gives false and one audit record.
- S2. **deep: The two ceremonies.** After: this design, T1, T2; over a fake of S1 until it merges.
  Files: `parlor_room/passkey.py` (new, with the strict CBOR reader), `tests/test_passkey.py`.
  Section 7: client data, authenticator data, flags, the key out of the attested data, the counter. Tests: each check
  of section 7 fails alone; the RFC 8949 examples; a key that is cut short; an unknown algorithm.
- S3. **deep: Version 3 of the access file, and `key`.** After: card-172 task 12 (same file).
  Files: `parlor_room/access.py`, `parlor_room/main.py`, `tests/test_access_passkeys.py`.
  `passkeys`, `passkey` on a device, the transition, `key` for one account with its question. Tests: the update of a
  version-2 file; an old cookie reaches only the two routes; the first passkey ends them in the same write; a race of
  two registrations; `key` in each state.
- S4. **deep: The routes.** After: card-172 tasks 11 and 14 (same files), S2 and S3.
  Files: `parlor_room/access_api.py`, `parlor_room/routes.py`, `parlor_room/server.py` (the `fresh` word and
  `401 touch_needed`), `tests/test_signin_api.py`.
  The eight routes of sections 2, 3 and 8, the challenge store, the throttle on each. Tests: every route as each role,
  signed out and in transition; a fresh touch ends after five minutes and at a restart; one body for every refusal.
- S5. **build: The name and the program.** After: this design.
  Files: `parlor_room/site_config.py`, `parlor_room/first_setup.py`, `tests/test_sign_in_name.py`.
  `sign_in.name`, `sign_in.openssl`, `localhost` in a new configuration and in each printed link, the line of section 5.
- S6. **build: The sign-in page and the first passkey.** After: card-172 task 16 (same files).
  Files: `parlor_room/web/access/sign-in.js`, `parlor_room/web/access/sign-in.css`, `parlor_room/web/app.js`,
  `tests/test_sign_in_page.js` (the browser's API is a fake).
- S7. **build: The fresh touch on the page.** After: card-172 task 8.
  Files: `parlor_room/web/core/touch.js` (new), `parlor_room/web/core/api.js`, `tests/test_touch.js`.
  One place answers `touch_needed` and sends the request again; "Allow" and People need no code of their own.
- S8. **build: Passkeys and "Add a device" in Devices.** After: card-172 task 18 (same files).
  Files: `parlor_room/web/access/devices.js`, `parlor_room/web/access/devices.css`, `parlor_room/web/access/qr.js`
  (new: a code for a short link, checked against known pictures), `tests/test_devices_passkeys.js`, `tests/test_qr.js`.
- S9. **build: `doctor` and the words.** After: S3 and S5.
  Files: `parlor_room/onboard/doctor.py`, `docs/sign-in.md` (new), `docs/security-model.md`, `README.md`.
- S10. **deep: The whole.** After: all.
  Files: `tests/test_passkey_site.py`, `tests/test_passkey_page.js`.
  The real server and file: first device, second device by link, a new person's link, a touch for "Allow", a removed
  passkey, the lost phone, the update with two people. Then one run by hand on a real phone and a real laptop.

**What changes in card-172's tasks.** None falls away.

| Task of card-172 | | The change |
|---|---|---|
| 4, the server's shared names | changes | `Principal` gains `fresh` and `transition`, in the fake too; a row of the table may hold `fresh` |
| 9, the throttle and the audit fields | stays | S4 puts the new routes under its limit and adds the audit field `passkey` (a short ID, never a key) |
| 11, the table on every request | changes | It also checks the `fresh` word and answers `401 touch_needed` |
| 12, the access file | changes | It writes version 3 at once: the collection `passkeys`, empty, and `passkey` on a device. S3 adds the transition and `key` |
| 14, accounts and devices | changes | `/api/enroll` alone gives a cookie only in link sign-in; it gains "Make a sign-in link" for an account, after a touch |
| 17, the People section | changes | The command to copy becomes the button "Make a sign-in link"; the command stays as a second way |
| 13, 15, 19 and 22 (sessions by role, mail, the mail view, room posts by person) | stay | |
| 16 and 18 (identity first, the Devices section) | stay | S6 and S8 follow them in the same files |
| 26 and 28 | change | The test of 26 signs in with the helper's passkeys; the upgrade guide of 28 gains section 9 |

In the first-install design: setup prints `localhost`, the link's page is "Make a passkey", "Allow" asks for the
touch, and `doctor` checks `openssl`.
