# Design: sign-in with passkeys (release 0.4.0)

Today a browser gets in with a one-use link from the terminal and keeps a cookie for 30 days; whoever holds that
cookie holds the site. This design puts a passkey in front: the person's own device proves who signs in, with a
finger, a face or its PIN. It builds on [card-172](card-172.md) (accounts, roles, devices) and changes its section 4.
Marks: **[spec]** W3C Web Authentication Level 3, read on 2026-12-22; **[SC]** W3C Secure Contexts; **[NOT KNOWN:
Tn]** try `Tn` of section 12 settles it; **[code]** read in this repository. No code comes with this page.

## 1. Summary of decisions

1. **A passkey is the only way to sign in** on a site in passkey mode. A one-use link does one thing there: it lets a
   browser make a passkey for one account. A link comes from the server's terminal, or from an owner who has just
   proved who they are. A cookie alone never makes a passkey and never makes a link.
2. **The server's terminal is the only way back:** `parlor-room key`. No mail, no recovery codes, no second secret.
3. **A session lasts 30 days on a device.** A normal message never asks for the finger. Giving power does: each such
   act gets its own touch, good for that one act and no other (section 8).
4. **No outside package.** The server gives the signature check to the system's `openssl` program, behind one
   function, for ES256 and RS256 only. Every doubt there means "not signed in" (section 6).
5. **A passkey needs a name, and Parlor needs a name of its own.** The default is `http://parlor.localhost:8447`. A
   real name needs HTTPS with a trusted certificate. A bare IP address can have no passkey [spec 5.1.3].
6. **The mode is written down,** in one place: `link` or `passkey`. The server never changes it by itself.
7. **The update changes nothing until it is proved.** A site keeps `link` after the update. The owner turns passkeys
   on at the terminal; the site changes mode only after the owner's first passkey has signed in once (section 9).

## 2. A link, a challenge, and the first device

**A link** is stored as a digest with its account, the account's revision, an end ten minutes later, its
**purpose** and **who made it** (`by`: the terminal, or the account, session and passkey of the touch).

| Purpose | Made by | What it can do | Used up |
|---|---|---|---|
| `session` | The terminal, in link mode only | Signs a browser in, as in v0.3 | At that sign-in |
| `passkey` | The terminal, or a touch (section 3), in passkey mode only | Normal enrollment: one passkey for its account | In the write that stores the proved passkey |
| `mode-change` | Only `parlor-room passkeys on` at the terminal | The owner's first passkey **and** the change of the site's mode, in one write (section 9) | In that write |

A link also ends at its time, after 5 tries that failed, by `key`, by a changed revision or a disabled account, and
when the session or the passkey in its `by` is removed. A try that fails or is cancelled does not use it up. No
purpose does the work of another: a `passkey` link never changes the mode.

**A challenge** is 32 random bytes in memory with its purpose (`register`, `prove`, `sign-in` or `authorize`) and its
owner: the link, or the session, account, revision and act. It ends after two minutes. Links and challenges are
**taken out before they are judged**, under the lock: a second answer finds nothing. At most 4 challenges with
an owner wait for one address and 64 for the site; one more is refused with `429`. The `sign-in` challenges have no
owner. They are counted apart with the same two limits, and at a limit the oldest one gives way to the new one.

1. `parlor-room setup` and `parlor-room key` print a link: `http://parlor.localhost:8447/#…`. The page behind it
   shows the site's name, "Make a passkey for this site" and one button. A look uses nothing.
2. The press asks for the options (`POST /api/passkey/options` with the link's key). The server makes a `register`
   challenge for this link. The options ask for a passkey that the device finds by itself (`residentKey: "required"`
   [spec 5.4.6]), for the finger (`userVerification: "required"`) and for no attestation. The user handle is the
   account's random ID [spec 5.4.3]. For a `passkey` link, the passkeys that the account has are named as excluded. For
   a `mode-change` link none is: `passkeys off` keeps the passkeys, and the device that holds one can make the new one.
3. The browser makes the passkey; the page sends it (`POST /api/passkey/register`). The server checks it (section 7)
   and keeps it as **pending**, in memory, for two minutes: the credential ID, the key, the link's digest, the
   account with its revision, and the link's purpose. Nothing is written and the link still lives.
4. **The proof.** The server gives a `prove` challenge that names this pending record, and the options allow that one
   credential ID only. The answer must come from exactly that credential. The commit looks again: the same link,
   unused; the same revision; the same purpose. Then one write stores the passkey with the link's `by`, uses the
   link up and gives the session's cookie. So no account depends on a passkey that has not signed in once, and a
   proof for one pending passkey proves no other. Two browsers with one link have one winner.

## 3. The next devices, and a new person

| The person has | What happens | What we build |
|---|---|---|
| A passkey that syncs (the phone's and the laptop's keychain are one) | The new device shows "Sign in", the system offers the passkey, one touch | Nothing: sign-in asks for any passkey of this site (`allowCredentials` empty [spec 5.5]) |
| A phone with the passkey, and a computer without | The computer's browser offers "Use a phone": it shows its own code, the phone scans it | Nothing. The browser and the phone do it **[NOT KNOWN: T3]** |
| A device that shares nothing | On a signed-in device: Settings → Devices → **Add a device**, a touch, then a code to scan and the same link as text. The new device opens it and does section 2 | `POST /api/devices/link`: a link of purpose `passkey` for the caller's own account |
| Nothing yet: a new person | An owner: Settings → People → the account → **Make a sign-in link**, a touch, the link once on the screen | `POST /api/accounts/link`, for an enabled account of this site |

Both routes need the touch of section 8 for exactly this act and this account, and write an audit record. The link's
`by` names the new session that this touch made; when that session or its passkey is removed, the link ends. So
card-172's rule changes: the terminal is no longer the only place that makes a link, and no link is made without a
terminal or a touch. An account holds at most 8 passkeys; the page lists each with a name that the person can change,
the day of the last use, and "syncs" where the device said so.

## 4. The lost phone, and every other way out

| Case | The way |
|---|---|
| A planned change (a new phone) | Add the new device first, then remove the old passkey, with a touch. Nothing else ends |
| A lost or stolen device, and another device is signed in | Settings → Devices → **This device is lost**, with a touch: at once its passkey, its sessions and streams, and every pending link and challenge that it made end. The page then lists what that passkey authorized in its last 30 days (links used, passkeys made, accounts changed) with "Remove" ticked for each |
| A passkey that syncs | It is one passkey on many devices. Removing it ends every copy at once; the site cannot end one copy. The page says so before the press |
| A lost device, and no other is signed in | At the server's terminal: `parlor-room key` (with `--account ID` when there are more owners). It removes that account's passkeys, sessions, links and challenges, and prints one link of purpose `passkey` |
| The last passkey of an account | The page does not remove it. Only `key` does, and it gives the new link in the same step |
| The site's name changes | Every passkey belongs to the old name and is dead. `doctor` says so before the change; then `key` for each person |
| Nobody can reach the terminal | There is no way in. This is the design, and the security page says it in one sentence |

`key` asks first: `This removes Robin's 2 passkeys and signs Robin out everywhere. Go on? [y/N]`. Before it removes
anything it proves that it can write the access file and print the link; else it stops and changes nothing. Its
link always has the site's one canonical origin, the scheme, name and port that a browser shows.

## 5. The name, the host, and a site without a certificate

A passkey belongs to a name, the RP ID. The browser gives one only on a secure page [spec 5], and only when the
page's host is a domain name, with the RP ID that host or a suffix of it [spec 5.1.3 step 7, 5.11]. `localhost` and
every name that ends in `.localhost` count as secure with no certificate [SC, "is origin potentially trustworthy"].
A loopback address such as `127.0.0.1` is secure too, and still fails the domain check: it can have no passkey.

**A host of its own.** A cookie belongs to a host and not to a port. Under plain `localhost`, every other program
that serves a page on this computer (a development server that an agent started, for example) would get Parlor's
cookie and could set one. So setup writes `parlor.localhost:8447` into `hosts`; that name is the RP ID, the cookie
has no `Domain` and goes to this host alone, and every printed link uses it. Whether each browser finds
`parlor.localhost` by itself is **[NOT KNOWN: T1]**; where one does not, setup says the one entry for the hosts file.

| The site is reached as | Passkeys | What the program does |
|---|---|---|
| `http://parlor.localhost:8447`, on the same computer or through `ssh -L` | Yes, with no certificate | The default of a new site |
| `https://parlor.example.net`, a real name with a trusted certificate in front, and no other service under that host | Yes | `sign_in.name` holds the name; it must be one of `hosts`. On HTTPS the cookie also gets the `__Host-` prefix |
| `http://localhost:8447` | Not offered | The page moves to `parlor.localhost`; plain `localhost` only as a written `sign_in.name`, with the warning about other programs |
| `http://127.0.0.1:8447`, or any bare IP address | No, never | On this computer the page moves to `parlor.localhost`. Else: "Passkeys need a name. Open this site as …" |
| A name with a certificate that the browser does not trust, or over plain HTTP | No | The site stays in `link` mode |

**Loopback stays local.** A site whose name ends in `localhost` binds to loopback only and takes requests from
loopback only; with any other `binds` it does not start. A phone reaches it through `ssh -L`, which ends on loopback.

**`link` mode is a choice that is written.** A new site and an updated site start in `link`. Setup runs the proofs
of `passkeys on` (section 9) and prints a `mode-change` link when they hold, else a `session` link and why. In `link`
mode one line in Settings and in `doctor` says what is missing: `Passkeys are off: this site has no name that a
passkey can use (HTTPS with a trusted certificate, or parlor.localhost)`, or `…: they need the program openssl,
version 1.1.1 or newer, at /usr/bin/openssl`. In `passkey` mode nothing falls back: when the name or `openssl` fails
later, nobody signs in until it is cured or the owner changes the mode at the terminal.

## 6. The signature check: `openssl` behind one function

Python's standard library has hashes and no public-key check. Three ways were weighed. Code of our own (about 300
lines of arithmetic) costs the person nothing, but few would read it, and one fault takes a false signature for a
true one. The package `cryptography` is read by many, but it ends "no outside package" and puts a `pip install` with
a compiled part before the first start. **Decision: the system's `openssl` program.** It is read by many and is there
on most systems. Its risks are a wrong program in its place and an answer that is read too kindly; these rules
close them:

- **One file, one function:** `parlor_room/passkey_verify.py`, `verify(algorithm, public_key, data, signature)`. It
  gives true or false and raises nothing to its caller.
- **A fixed absolute path and a fixed argument list.** `/usr/bin/openssl`, or the absolute path in `sign_in.openssl`;
  never a name that the `PATH` resolves. The file and its folders belong to root and no other account can write them.
  No shell, an empty environment, the working folder `/`.
- **No input on a command line.** The data goes to standard input. The key (built by us as a DER public key from the
  stored numbers) and the signature go through two pipes that the child inherits **[NOT KNOWN: T5]**; else through
  two files in a new folder with mode 0700 that the call removes.
- **Limits before the child starts:** a signature of at most 600 bytes, data of at most 6 KiB, a request body of at
  most 16 KiB, the throttle of card-172 4.7, and at most 4 checks at one time for the site; a fifth gets `429`.
  **A time limit of 5 seconds,** then the child is killed.
- **Every doubt is "no".** True needs all of: exit status 0, the exact answer `Verified OK`, nothing on standard
  error. A missing program, a version older than 1.1.1, a time-out, a signal, any other output, any exception: false,
  "not signed in", and an audit record with the kind of failure. No path of the code turns a failure into a sign-in.
- **The algorithm is pinned.** The check uses the algorithm and the key that were stored with the passkey. Nothing in
  a request chooses them. Only ES256 (ECDSA on P-256 with SHA-256, ASN.1 DER) and RS256 (RSASSA-PKCS1-v1_5 with
  SHA-256) exist [spec 6.5.5]. Before the call our code refuses what it can judge itself: a key of another type or
  curve, a compressed point, a modulus outside 2048 to 4096 bits, an even exponent, an ES256 signature that is not
  strict DER of two numbers from 1 to n-1.
- **The known vectors run against our function:** Project Wycheproof (`ecdsa_secp256r1_sha256`, `rsa_signature_2048`,
  `3072` and `4096` with SHA-256) and the signature-verification vectors of NIST's CAVP; for the small CBOR reader
  the examples of RFC 8949, appendix A. Every invalid vector must give false. One that the installed `openssl` takes
  for true is a finding: our check before the call gets stricter until it is false.

## 7. What the server checks

Each ceremony has three parts: **take** the challenge out under the lock; **judge** with no lock held (the child
process runs here); then **look again and commit** under the lock. The second look reads the access file anew: the
account is enabled with the revision that the challenge named, the passkey is there with the same key and algorithm
(at registration: its ID is still unknown and the link lives). For an `authorize` it also sees that the session
exists and has not reached its end, and that the role still allows this exact act on this target. Else: refused.

| Check | Registration [spec 7.1] | Sign-in and authorize [spec 7.2] |
|---|---|---|
| The bytes | The client data is hashed and read as the **original bytes** that came, never a form that we wrote again. The ID is base64url with no padding, equals `rawId` and the ID inside the attested data, and has 1 to 1023 bytes. The attestation object is a map of exactly `fmt` "none", an empty `attStmt` and `authData`, with no byte after it; the flag AT is set and ED is not | The same for the client data and the ID. The flags AT and ED are not set |
| Client data `type` | `webauthn.create` | `webauthn.get` |
| Challenge | The `register` challenge of this link | The challenge of this try, with its purpose |
| `origin` | Exactly the site's own origin, with scheme and port | The same |
| Framing | `crossOrigin` is false or absent, and no `topOrigin`. The pages also send `frame-ancestors 'none'` | The same |
| RP ID hash | The SHA-256 of `sign_in.name` | The same |
| Flags [spec 6.1] | UP and UV set. BS only with BE | UP and UV set. BS only with BE, and BE as it was stored: a change is a refusal |
| The passkey | The ID is not known; the key is one of the two kinds and well formed | The ID is known; the stored algorithm and key are used. Proof: it is the pending one |
| Who | The account of the link | Sign-in and proof: the user handle **must** be there and name the passkey's account [spec 7.2 step 6]. Authorize: the passkey's account is the session's own, and a user handle that is sent must name it too |
| Signature | None to check without attestation | True over the authenticator data followed by the SHA-256 of the client data [spec 6.3.3] |
| Counter [spec 6.1.1] | Stored | When the stored or the new one is not zero and the new one is not larger: refusal and an audit record. Else the new one is written in the commit, only if the stored one is still what the judge read |
| Extensions | None asked; any output is ignored | The same |

Every refusal is the same `401` body, as in card-172 4.7, and counts in the same two throttles.

**The access file, version 3** adds to card-172's version 2. Values are invented:

```json
"sign_in": {"mode": "passkey", "changed": 1790000000, "by": "terminal"},
"passkeys": [{"id": "<credential ID>", "account": "a3f09c1d2b7e", "revision": 4, "label": "Phone",
              "algorithm": -7, "key": {"x": "<32 bytes>", "y": "<32 bytes>"}, "count": 0,
              "backup_eligible": true, "backed_up": true, "made": 1790000000, "last_used_day": "2026-12-22",
              "by": {"account": "a3f09c1d2b7e", "passkey": "<credential ID>"}}]
```

**The mode lives here and nowhere else.** `sign_in.mode` is in the access file, so one atomic write changes the mode
together with the passkey that proves it; the configuration holds only `sign_in.name` and `sign_in.openssl`. A link
gains `purpose` and `by`, and a device record gains `passkey`, the ID of the passkey that made it; removing a
passkey ends its devices. A public key is no secret, but whoever can write the file can add a key.

## 8. How long a session lasts, and what asks for the finger again

| Event | The finger |
|---|---|
| A message, Stop, an answer to a prompt, a room made or renamed, an agent added to a room, reading anything | Never |
| The cookie is 30 days old, or the server ended it (`key`, a removed passkey, a changed role) | Once, to sign in |
| "Allow" of agents that want to join; a power switch turned **on** | A touch for this act |
| People: a new account, a role, a mail grant, enabling, a sign-in link; "Add a device"; removing a passkey or another person's device | A touch for this act |
| A power switch turned off, signing out, revoking one's own device | Never: taking away is always free |

**A touch is for one act.** There is no "fresh for some minutes". A route with the word `touch` in its row of
`routes.PERMISSIONS` answers `401 touch_needed` with an `authorize` challenge, bound to the route, to the SHA-256 of
the exact request body (the act and its targets), to the account, to this session and to the account's revision. The
page asks for a passkey of this account and sends the same request again with the answer. The server takes the
challenge out, judges, looks again, and does the act in that request. The answer does nothing a second time, and
nothing for another act, target or session. "Allow" for several waiting agents is one act that names all of them:
one touch. The system's sheet cannot show the act; our dialog names it, and a page that lies is a thief inside.

**A new session at each sign-in and each touch:** a new cookie value, and the old one ends in the same write. The
streams of the old value close then too, and the page opens them again. The 30 days count from the last sign-in.

**Requests that change something** must be a `POST` with a JSON body, the cookie (`HttpOnly`, `SameSite=Strict`,
`Secure` on HTTPS, no `Domain`), an `Origin` header that is exactly the site's own (a missing one is refused), and,
where the browser sends it, `Sec-Fetch-Site: same-origin`. The server sends no header that lets another origin read
an answer. The two ceremonies add the origin inside the signed client data.

**When a right is lost** (a removed passkey or device, a role, `key`, a disabled account), the server closes the open
streams of those sessions in the same step and not at their next look.

## 9. The update to 0.4.0

1. **The update changes no sign-in.** The first start writes version 3 of the access file with no passkey and
   `mode: "link"`. `serve` and Settings say: `Passkeys are off. Turn them on: parlor-room passkeys on`.
2. **`parlor-room passkeys on`, at the terminal,** first proves four things and changes nothing when one fails: the
   name is fit for a passkey and is Parlor's own host; `openssl` passes a known true and a known false signature; an
   enabled owner exists; and the way back works **at the browser's canonical origin**: it makes and ends a `session`
   link in the access file, and asks the running server at that origin for the page of a link. Then it prints one
   link of purpose `mode-change` for the owner. Normal enrollment cannot do what follows.
3. The owner opens it and makes the passkey with its proof (section 2). **That one write** stores the passkey, sets
   `mode: "passkey"` and ends the owner's old cookies and links. Until then the site is as it was; a stop in the
   middle leaves `link`.
4. **Everybody else signs in again once.** An old cookie of another account is still a session until its own 30 days
   end: it reads and sends as its role allows, shows "Make your passkey: ask an owner for a link", and can do no act
   that needs a touch, so it makes no passkey and no link. The owner makes each person's link after a touch, or the
   terminal does. When an account's first passkey is stored, its old cookies end.
5. `parlor-room key` is the way back at every moment. `parlor-room passkeys off` at the terminal writes `link`
   again, asks first, and says what that opens. A site from v0.2 follows card-172 4.6 first.

## 10. Which holes this closes

| Open today | After 0.4.0, in passkey mode (in `link` mode nothing closes) |
|---|---|
| A stolen cookie (a copied browser profile, a fault of the page) can allow every waiting agent and then write into its terminal | **Closed for "Allow" and for every power:** each needs a touch for that act, which the thief does not have |
| A stolen cookie can make itself a second way in | **Closed:** a link and a passkey need a terminal or a touch |
| Another program on `localhost` gets Parlor's cookie, or sets one | **Closed** by the host of its own |
| An agent that drives a browser of the same account can press "Allow" for itself | **Closed,** as long as the passkey needs a person: a finger, a face or a PIN that the agent does not know |
| Whoever sees the terminal's link first has the site for 30 days, and nobody notices | **Smaller:** the link makes one passkey and ends; the true owner then cannot use it, runs `key`, and the thief is out |
| A stolen cookie can read everything and send a normal message to an agent that is allowed; text typed into a terminal is a command | **Stays,** by decision: a message never asks for the finger. It ends with the session, the role or `key` |
| A process that runs as the server's account can write the access file or answer an agent's helper in the server's place | **Stays.** No sign-in closes a thief who is already the server |

## 11. The screens, in words

**Sign-in.** A quiet page: the word "Parlor Room" (a signed-out browser learns no site name), one wide button
"Sign in with a passkey", and in small letters "Lost your device? Run `parlor-room key` on the computer where Parlor
Room runs." A refusal is one sentence under the button: "That passkey is not known here." or "Too many tries."

**The first passkey.** Behind the link: the site's name, a small picture of a key, "This device will open Parlor Room
with your finger, face or PIN. Nothing leaves this device.", and the button "Make a passkey". The system asks twice;
between, the page says: "Made. Now sign in with it once, so that we know it works." Then: "Done."

**A touch** is a small dialog of ours, "Confirm it is you: allow Garden and Desk to join", then the system's sheet.
**Devices.** "Your passkeys", each with its name, "syncs" or "this device only", the last day of use and "Remove"
(the last one shows "Last passkey. Remove with `parlor-room key` command"). Under them "Add a device": after the
touch, a square code to scan, the link as text with "Copy", and "Works once, for ten minutes." **The lost phone,**
in `docs/sign-in.md`, is three pictures: the terminal with `parlor-room key` and its question; the printed link; the
page "Make a passkey".

## 12. Failure cases and tries

A browser or device with no passkeys sees, in the button's place: "This browser cannot make a passkey. Use a current
browser, or sign in on your phone." The link is not used up. The races are in sections 2, 7 and 8.

**Tries,** before tasks S1 and S2, with a scratch site and invented accounts: T1 that `http://parlor.localhost:PORT`
opens, keeps its cookie to itself, and makes and uses a passkey in Chrome, Firefox and Safari, on a desktop and
through `ssh -L` from a phone; T3 which devices show their own "use a phone" code; T4 that the page moves from
`127.0.0.1` to the name and keeps the link's key; T5 that `openssl dgst -sha256 -verify` reads a DER key and a
signature from inherited pipes; T6 that the `__Host-` prefix, with the path that it needs, breaks nothing.

## 13. Build tasks

In the form of card-172, section 11: one pull request and about 30 minutes each, no two tasks of one step in one
file. Tests use invented data and no real authenticator: a helper makes keys and signatures with the system's
`openssl` and skips where there is none.

**New shared names.** `passkey_verify.verify(algorithm, key, data, signature)`; `passkey.registration(...)` and
`passkey.assertion(...)` give the judged record or raise `Refused`; `challenges.take(...)`; `access.principal(token)`
gains `mode`; a row of `routes.PERMISSIONS` may hold the word `touch`.

- S1. **deep: The signature check.** After: this design, T5. One review by a model of another maker than the builder's.
  Files: `parlor_room/passkey_verify.py` (new), `tests/test_passkey_verify.py`, `tests/vectors/` (new, with a
  `README` of sources and licenses), `NOTICE`.
  Tests: every vector; a false program in the place of `openssl` that answers `Verified OK` late, on standard error,
  with status 1, with spare output, or never; a missing and an old program; a path that another account can write;
  no argument holds a byte of the input; five checks at once; each gives false and an audit record.
- S2. **deep: The two ceremonies.** After: this design; over a fake of S1 until it merges.
  Files: `parlor_room/passkey.py` (new, with the strict CBOR reader), `tests/test_passkey.py`.
  The table of section 7. Tests: each row fails alone; a synced passkey (BE and BS set, counter always 0); BE that
  changes; a missing user handle; a handle of another account; a framed page; the RFC 8949 examples; a key cut short.
- S3. **deep: Links and challenges with a purpose.** After: this design.
  Files: `parlor_room/challenges.py` (new), `tests/test_challenges.py`.
  Tests: two answers at once; one purpose used for another; a link ended by `key`, a revision and its `by`; the limits.
- S4. **deep: Version 3 of the access file, `key`, and `passkeys on`.** After: card-172 task 12 (same file).
  Files: `parlor_room/access.py`, `parlor_room/main.py`, `tests/test_access_passkeys.py`.
  Tests: the update of a version-2 file changes no sign-in; each proof that fails changes nothing; the mode changes
  only with the owner's proved passkey; an old cookie makes no passkey and no link; a new cookie value at a sign-in
  and a touch; a race of two registrations and of two counters; the last passkey; `key` in each state.
- S5. **deep: The routes.** After: card-172 tasks 11 and 14 (same files), S2, S3 and S4.
  Files: `parlor_room/access_api.py`, `parlor_room/routes.py`, `parlor_room/server.py` (the `touch` word, the checks
  of a changing request, closing the streams), `tests/test_signin_api.py`.
  Tests: every route as each role, signed out, in each mode; a touch for one act refused for another act, target,
  session and after a role change; no `Origin`; a cross-site `Sec-Fetch-Site`; a stream closes when its passkey goes.
- S6. **build: The name and the host.** After: this design, T1.
  Files: `parlor_room/site_config.py`, `parlor_room/first_setup.py`, `tests/test_sign_in_name.py`.
  `sign_in.name` and `openssl`; `parlor.localhost` in a new configuration; loopback only for such a name.
- S7. **build: The sign-in page and the first passkey with its proof.** After: card-172 task 16 (same files).
  Files: `parlor_room/web/access/sign-in.js`, `parlor_room/web/access/sign-in.css`, `parlor_room/web/app.js`,
  `tests/test_sign_in_page.js` (the browser's API is a fake).
- S8. **build: The touch on the page.** After: card-172 task 8.
  Files: `parlor_room/web/core/touch.js` (new), `parlor_room/web/core/api.js`, `tests/test_touch.js`.
- S9. **build: Passkeys and "Add a device" in Devices.** After: card-172 task 18 (same files).
  Files: `parlor_room/web/access/devices.js`, `parlor_room/web/access/devices.css`, `parlor_room/web/access/qr.js`
  (new, checked against known pictures), `tests/test_devices_passkeys.js`, `tests/test_qr.js`.
- S10. **build: `doctor` and the words.** After: S4 and S6.
  Files: `parlor_room/onboard/doctor.py`, `docs/sign-in.md` (new), `docs/security-model.md`, `README.md`.
- S11. **deep: The whole.** After: all.
  Files: `tests/test_passkey_site.py`, `tests/test_passkey_page.js`.
  The real server and file: `passkeys on` with each proof, first device, second device by link, a new person's link,
  one touch for two agents, a removed passkey, the lost phone, two people through the update. Then one run by hand
  on a real phone and a real laptop.

**What changes in card-172's tasks.** None falls away.

| Task of card-172 | | The change |
|---|---|---|
| 4, the server's shared names | changes | `Principal` gains `mode`, in the fake too; a row of the table may hold `touch` |
| 9, the throttle and the audit fields | stays | S5 puts the new routes under its limit and adds the audit field `passkey` (a short ID, never a key) |
| 11, the table on every request | changes | It also knows the `touch` word, answers `401 touch_needed`, and closes a stream at once when a right is lost |
| 12, the access file | changes | It writes version 3 at once: `passkeys`, empty, `purpose` on a link, `passkey` on a device. S4 adds the rest |
| 14, accounts and devices | changes | It gains "Make a sign-in link" for an account, after a touch |
| 17, the People section | changes | The command to copy becomes the button "Make a sign-in link"; the command stays as a second way |
| 13, 15, 19 and 22 (sessions by role, mail, the mail view, room posts by person) | stay | |
| 16 and 18 (identity first, the Devices section) | stay | S7 and S9 follow them in the same files |
| 26 and 28 | change | The test of 26 signs in with the helper's passkeys; the upgrade guide of 28 gains section 9 |

In the first-install design: setup prints `parlor.localhost`, the link's page is "Make a passkey", "Allow" asks for
its touch, and `doctor` checks `openssl` and the name.
