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
4. **No outside package.** The server checks the signature with code of our own on Python's standard library, for
   ES256 and RS256 only. That code is small, checks public data only, and ships with the known test vectors and a
   reader that is not its builder's model family (section 6).
5. **A passkey needs a name.** `http://localhost` works with no certificate. A real name needs HTTPS with a trusted
   certificate. A bare IP address cannot have a passkey at all [spec 5.1.3]. A site without a name keeps the link
   sign-in of v0.3 and says so (section 5).
6. **The update locks nobody out.** Each person makes a passkey once. Until an account has its first passkey, its old
   sign-in and the terminal's link still open the door to "Make a passkey" and to nothing else (section 9).

**What stays as it is:** accounts, roles, the revision, the last-owner rule, the policy table, the throttle of
failed sign-ins, the private access file with its lock, the cookie's name and flags, every gate of an agent's owner.

## 2. The first device

1. `parlor-room setup` and `parlor-room key` print a one-use link as today, now with the name `localhost`:
   `http://localhost:8447/#…`. It lives ten minutes.
2. The page behind the link shows the site's name, "Make a passkey for this site" and one button. A look uses nothing.
3. The press asks the server for the options (`POST /api/passkey/options` with the link's key). The server makes a
   challenge of 32 random bytes that belongs to this link, and uses nothing up.
4. The browser asks the person for the finger and makes the passkey. The page sends the result
   (`POST /api/passkey/register` with the link's key).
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

"Add a device" is the first browser route that makes a link: for the caller's own account only, after the fresh
touch, with an audit record. A link for another person still comes from the terminal (question 2 of section 13). An
account holds at most 8 passkeys; the page lists each with a name that the person can change, the day of the last
use, and "syncs" where the device said so (flags BE and BS [spec 6.1]).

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
| A name with a certificate that the browser does not trust, or a name over plain HTTP | No | `doctor`: `This site has no name that a passkey can use, so it signs in with links only. See docs/sign-in.md` |

**So a small install without a certificate gets passkeys on `localhost`,** where setup puts it; a phone reaches it
through the SSH line of the first-install design. A site that is served under an address gets no passkey. It keeps
the link sign-in of v0.3 with `sign_in.mode: "link"`, a yellow line in Settings and the sentences about a stolen page
in the security page. The server chooses nothing by itself: a new site has `passkey`, and a site that cannot have one
does not start until its owner writes `link`. A passkey for `localhost` is shared by every program that serves under
that name on the computer. Such a program gains nothing from a touch: the signed data holds the origin with its
port, and the server refuses every origin but its own (section 7).

## 6. The signature check: code of our own, or the first dependency

Python's standard library has hashes and no public-key check. Three ways:

| | Code of our own | The package `cryptography` | The system's `openssl` program |
|---|---|---|---|
| What it costs the person | Nothing | A `pip install` with a compiled part before the first start; the ten minutes of the first install do not hold | Nothing on most systems; one more thing that `doctor` checks |
| Who wrote and read the code | We did: about 300 lines | Many people, for years | Many people, for years |
| What can go wrong | A fault in our arithmetic or in a length check takes a false signature for a true one, and that is the whole door | A bad release or a taken-over package runs inside the server; the version must be pinned by its hash | A child process for each sign-in; key and data go through pipes; another `openssl` first on the `PATH` |
| Fits "one process, no outside packages" | Yes | No: it ends that promise | Half: no package, but an outside program on the sign-in path |

**Decision: code of our own, kept small and checked from outside,** under these conditions:

- **It only verifies.** There is no secret key, no random number and no timing to hide: every input is public. The
  hard parts of such code are all on the signing side, and we build none of them.
- **Two algorithms, nothing else.** ES256 (ECDSA on P-256 with SHA-256, signature in ASN.1 DER) and RS256 (RSASSA-
  PKCS1-v1_5 with SHA-256) [spec 6.5.5]. The options name only these two. Anything else is refused at registration.
- **One file, one function:** `parlor_room/passkey_verify.py`, `verify(algorithm, public_key, data, signature)` gives
  true or false and raises nothing to its caller. A later release can put a package behind this function in one day.
- **Strict inputs.** ES256: `r` and `s` between 1 and n-1, the point on the curve and not at infinity, uncompressed
  only, DER with no spare byte. RS256: a modulus of 2048 to 4096 bits, an odd exponent, and the padded block is
  **built and compared whole**, never read apart (the known forgery of this scheme lives in a lenient reader).
- **The known vectors are in the tests:** Project Wycheproof (`ecdsa_secp256r1_sha256`, `rsa_signature_2048`, `3072`
  and `4096` with SHA-256), the signature-verification vectors of NIST's CAVP for both, and for the small CBOR reader
  the examples of RFC 8949, appendix A. Every vector must give the stated answer, the invalid ones above all.
- **A differential test** where the system has `openssl`: 10,000 true, changed and random signatures for each
  algorithm must get the same answer from both. It runs in the tests, never in the server.
- **A reader that is not the builder.** The task is `deep`, and one of its two reviews comes from a model of another
  maker than the builder's. The pull request lists every vector file with its source and its count.

If one condition cannot be met, the answer is `openssl` behind the same function, and not a weaker check.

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
in transition. A site with `sign_in.mode: "link"` has no transition.

## 10. Which holes this closes

| Open today | After 0.4.0 |
|---|---|
| A stolen cookie (a copied browser profile, a fault of the page) can allow every waiting agent and then write into its terminal | **Closed for "Allow" and for every power:** they need a touch that the thief does not have |
| A stolen cookie can make itself a second way in | **Closed:** a new device and a new passkey need a touch |
| An agent that drives a browser of the same account can press "Allow" for itself | **Closed,** as long as the passkey needs a person: a finger, a face or a PIN that the agent does not know |
| Whoever sees the terminal's link first has the site for 30 days, and nobody notices | **Smaller:** the link makes one passkey and dies; the true owner then cannot use it, runs `key`, and the thief is out |
| A person who leaves keeps a signed-in browser | Closed by card-172 already (the revision); now the passkey goes with it |
| A stolen cookie can read everything and send a normal message to an agent that is allowed; text typed into a terminal is a command | **Stays,** by decision: a message never asks for the finger. It ends with the session, the role or `key` |
| A process that runs as the server's account can write the access file or answer an agent's helper in the server's place | **Stays.** No sign-in closes a thief who is already the server |
| A stolen device that is unlocked, or whose PIN the thief knows | **Stays.** The passkey is as strong as the device's own lock |
| A site in `link` mode | **Nothing closes.** The page and `doctor` say so |

## 11. The screens, in words

**Sign-in.** A quiet page: the word "Parlor Room" (a signed-out browser learns no site name), one wide button
"Sign in with a passkey", and under it in small letters "Lost your device? Run `parlor-room key` on the computer where
Parlor Room runs." The press opens the system's own sheet. A refusal is one sentence under the button: "That passkey
is not known here." or "Too many tries. Wait a minute."

**The first passkey.** Behind the link: the site's name, a small picture of a key, "This device will open Parlor Room
with your finger, face or PIN. Nothing leaves this device.", and the button "Make a passkey". After it: "Done. This
link no longer works." In transition one more line on top: "Parlor Room now signs in with passkeys. Make yours once."

**A fresh touch.** No page: the system's sheet comes over the place of the press, with our line "Confirm it is you
to allow Garden." A cancel leaves everything as it was.

**Devices.** "Your passkeys", each with its name, "syncs" or "this device only", the last day of use and "Remove".
Under them "Add a device": after the touch, a square code to scan, the link as text with "Copy", and "Works once,
for ten minutes." **The lost phone,** in `docs/sign-in.md`, is three pictures: the terminal with `parlor-room key`
and its question; the printed link; the page "Make a passkey".

## 12. Failure cases and tries

| Case | What happens |
|---|---|
| The browser or the device has no passkeys | The button's place says: "This browser cannot make a passkey. Use a current browser, or sign in on your phone." The link is not used up |
| The person cancels the system's sheet | Nothing changes; the button is there again |
| The page is opened at `127.0.0.1` | It moves to `localhost` (section 5) |
| Two people open one link | One passkey is stored; the other gets "This link was used." |
| The server starts again during a sign-in | The challenge is gone; the page asks again by itself, once |
| A passkey is removed on the device and not on the site | It stays in the list as "not used since …"; the person removes it. The site cannot see it |
| The last passkey of the last owner is removed | Allowed after a second question that names `parlor-room key`; the last-owner rule guards the account, not the key |
| A security key with no PIN | It cannot give UV; registration says: "This key has no PIN. Set one, or use another device." |
| A counter that goes back | Refused, one audit record, and the Devices page marks the passkey: "Refused on …: its counter went back" |

**Tries,** before task S2 starts, with a scratch site and invented accounts: T1 read in the specification that the
API exists only in a secure context, and try that `http://localhost:PORT` makes and uses a passkey in Chrome, Firefox
and Safari, on a desktop and through `ssh -L` from a phone; T2 read steps 7 and later of section 7.2; T3 which
desktops and phones show their own "use a phone" code for row 2 of section 3; T4 that the page of today moves from
`127.0.0.1` to `localhost` without losing the link's key.

## 13. Build tasks

In the form of card-172, section 11: one pull request and about 30 minutes each, no two tasks of one step in one
file. Tests use invented data and no real authenticator: a helper makes keys and signatures with the system's
`openssl` and skips where there is none.

**New shared names.** `passkey_verify.verify(algorithm, key, data, signature)`; `passkey.registration(...)` and
`passkey.assertion(...)` give the stored record or raise `Refused`; `access.principal(token)` gains `fresh` and
`transition`; `routes.PERMISSIONS` rows gain the word `fresh`.

- S1. **deep: The signature check.** After: this design.
  Files: `parlor_room/passkey_verify.py` (new), `tests/test_passkey_verify.py`, `tests/vectors/` (new, with a
  `README` of sources and licenses), `NOTICE`.
  Section 6 in full. Tests: every vector; the differential test; a signature with a spare byte, `r` of 0, `s` of n, a
  point off the curve, a modulus of 1024 bits, an even exponent, a padded block with spare data at its end.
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
- S5. **build: The name.** After: this design.
  Files: `parlor_room/site_config.py`, `parlor_room/first_setup.py`, `tests/test_sign_in_name.py`.
  `sign_in.name` and `mode`, `localhost` in a new configuration and in every printed link, the start that refuses.
- S6. **build: The sign-in page and the first passkey.** After: card-172 task 16 (same files).
  Files: `parlor_room/web/access/sign-in.js`, `parlor_room/web/access/sign-in.css`, `parlor_room/web/app.js`,
  `tests/test_sign_in_page.js` (the browser's API is a fake).
- S7. **build: The fresh touch on the page.** After: card-172 task 8.
  Files: `parlor_room/web/core/touch.js` (new), `parlor_room/web/core/api.js`, `tests/test_touch.js`.
  One place that answers `touch_needed` and sends the request again; "Allow" and People use it with no code of theirs.
- S8. **build: Passkeys and "Add a device" in Devices.** After: card-172 task 18 (same files).
  Files: `parlor_room/web/access/devices.js`, `parlor_room/web/access/devices.css`, `parlor_room/web/access/qr.js`
  (new: a code for a short link, checked against known pictures), `tests/test_devices_passkeys.js`, `tests/test_qr.js`.
- S9. **build: `doctor` and the words.** After: S3 and S5.
  Files: `parlor_room/onboard/doctor.py`, `docs/sign-in.md` (new), `docs/security-model.md`, `README.md`.
- S10. **deep: The whole.** After: all.
  Files: `tests/test_passkey_site.py`, `tests/test_passkey_page.js`.
  The real server and file: first device, second device by link, a touch for "Allow", a removed passkey, the lost
  phone, the update from a version-2 file with two people. Then one run by hand on a real phone and a real laptop,
  written into the pull request.

**What changes in card-172's tasks.** Task 4: `Principal` gains `fresh` and `transition`, the fake too. Task 9: the
throttle also guards the sign-in and touch routes; the audit gains `passkey` (a short ID, never a key). Task 11: the
`fresh` word of a row. Task 12: it writes version 2 as designed, and S3 follows it; or, when it has not started, it
writes version 3 at once and S3 joins it. Task 14: no cookie comes from `/api/enroll` alone any more. Tasks 16 and
18: S6 and S8 follow them in the same files. Task 26: its test signs in with the test helper's passkeys. Task 28:
the upgrade guide gains section 9. In the first-install design: setup prints `localhost`, the link's page is "Make a
passkey", and "Allow" asks for the touch.

**Questions for the owner of the project.** (1) Code of our own for the signature check, with the conditions of
section 6, or the system's `openssl` behind the same function? (2) May an owner, after a touch, make the link for a
**new person** on the page, or does that stay at the terminal as card-172 has it? (3) A site with no name that a
passkey can use: does it keep the link sign-in (as designed here), or does 0.4.0 refuse to serve it anywhere but
`localhost`?
