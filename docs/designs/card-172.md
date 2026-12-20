# v0.3 — Mail room and individual sign-in

[Issue #45](https://github.com/fatherdoctor/parlor-room/issues/45) adds a read-only view of local mail
and gives each person a separate identity. A person signs in before the page learns even a session
label or a mailbox count. One site remains one trust group for conversations. Only enroll people
who may see **all** its sessions and shared room history, including future registrations.

The [roadmap](../../ROADMAP.md#v03-mail-room) specifies three roles, independent device revocation
and newest-first browsing. The role split and folder format below are proposed contracts. The
[security model](../security-model.md) and [install gate](../setup-and-recovery.md#install-gate)
still apply. Keep one host process, standard library Python, packaged assets and loopback by default.
This adds no listener, network mail client, external identity service or agent capability.

## What a person can do

| Caller | Read | Send and control | Administration |
|---|---|---|---|
| Signed out | Static sign-in shell only | Redeem one link | None |
| Viewer | Session list, transcripts, history, live updates, room posts and public delivery summaries, permitted mail | None | Own device list, sign out, revoke own devices, local preferences |
| Operator | Viewer reads plus pending prompts, queue state and operational room status | Send to enabled sessions, manage own held sends, use supported turn controls, answer enabled approvals and post to the shared room | Same as viewer |
| Owner | Operator reads plus settings, redacted action history, accounts and device inventory | Same gates as operator | Manage people and devices, site and session settings, participants, reply policy and mutes |

No role sends mail, replies, marks read, moves, deletes, downloads attachments or forwards mail
into a conversation through Parlor. Mail access is an additional allow-list per account, initially
empty even for the owner. The owner can assign only host-approved pairs. A browser owner cannot
grant filesystem access, change enrollment authority or stand in for a provider's OS owner.
Device self-service is independent of permission to write conversations.

Filter server responses by field as well as route. Strip pending actions, held text, control tokens
and permission counts from viewer snapshots and events. Show held text only to its author. Return
safe display defaults separately from editable settings. Transcript text may itself contain sensitive
requests. The viewer role cannot promise secrecy within that text.

## From a link to a person

Today [Access](../../parlor_room/access.py) stores a single pending digest and up to four unlabelled
sessions. A valid cookie answers a yes/no question. Extend the private access file outside the checkout
with a schema version and three collections.

- Accounts have a stable, never reused ID, display label, enabled flag, role, allowed pair IDs and
  authorization revision. Labels are presentation only. New accounts start as viewers.
- Pending enrollments hold a digest, target account ID, revision and absolute expiry. Replace only
  that account's previous invitation. The host issues the link after checking the enabled account.
- Browser sessions hold a random public device ID, account ID and revision, session digest, issue time
  and expiry. A device is one browser profile. The public ID cannot authenticate a request.

Keep the private directory, no-follow opens, exclusive lock, private temporary file, sync and atomic
replacement. Serialize read-modify-write operations including CLI changes. Reject malformed state,
unknown roles, dangling references and stale revisions. Never restore access from a settings backup.
On upgrade, refuse legacy cookies and links. Require explicit terminal `key` to initialize the first
owner and discard anonymous access. Preserve agent registrations and room history. Never guess who
owned an old browser, draft or queued send. Expire unowned pending work without dispatch.

1. The owner creates an account in Settings. The trusted terminal runs `enroll-device` with an
   explicit account ID. Keep the existing terminal or configured enrollment UID and exact origin
   checks. Give the intended person the fragment link privately. Possession suffices to claim it.
   No browser route issues keys. Keep `key` as global recovery, clearing every session and invitation
   and issuing one link for an enabled owner while retaining account policy. Refuse removal, disabling
   or demotion of the last enabled owner under the same lock.
2. Strip the fragment from history immediately and POST the key to `/api/enroll`. Retain 32 random
   bytes per secret, digest-only storage and constant-time comparison. Within one lock check the
   ten-minute deadline, revision, account and capacity, consume once and issue a fresh independent
   cookie. Keep four active devices per person. At capacity require explicit revocation instead of
   silently evicting another device. Concurrent redemption has one winner.
3. Keep `parlor_room_operator` as an opaque host-only cookie with Path=/api, HttpOnly, SameSite=Strict,
   Secure on HTTPS and a fixed 30-day maximum enforced on the server. The name confers no role.
   On account switch revoke the current browser session and clear its state. Sign-out removes the
   record and expires the cookie. Revoking a lost device by ID leaves every other device valid.
   Role, scope or enabled-state changes increment the account revision and invalidate all its devices
   and links. Re-enabling never revives one.
4. Before redemption reserve an attempt under a lock in bounded rolling counters keyed by the actual
   peer and site, ignoring forwarded headers. Start with five failures per peer and thirty site-wide
   per minute. Release successful reservations. Return the same denial for invalid, used, expired or
   disabled credentials and 429 with Retry-After when full. No per-key buckets. A shared peer can
   temporarily block others. Counters expire and reset on process restart.
5. Extend the v0.2 audit allow-list with opaque actor, subject and device IDs and validated old/new
   roles. Record UTC time, action and result for failed and throttled attempts, enrollment, resets,
   logout, revocations, account and scope changes, refused access and existing sends and decisions.
   Use an anonymous actor before authentication. Omit secrets, digests, links, labels, addresses,
   queries, paths, mail content, conversation text and approval details from logs and errors.

## Enforcement on the v0.2 room

This checkout still dispatches requests in [server.py](../../parlor_room/server.py). Build on the
[planned v0.2 route table and device interface](../architecture.md#32-interface-the-route-table-routespy)
after the split. Add `access_api` and `mail_api` to its fixed tuple and require a permission on every
route. Reject missing declarations at startup. Keep Host, Origin on writes, body bounds and cookie
checks ahead of handlers. Enrollment remains the sole anonymous API. Resolve `request.device` from
current state on each request with account ID, role, revision and scopes. Ignore client identity
claims. Return 401 for lost authentication, 403 for forbidden actions and identical 404 responses
for hidden and missing resources. Serve private data with no-store.

- Authenticated `GET /api/me` returns safe identity, capabilities and own devices. POST logout and
  device revocation check ownership or owner role. Owner-only account list and update routes use
  revision checks, including for grants. Repeat authorization at commit or dispatch. Serialize that
  decision with revocation. Already submitted provider input cannot be recalled.
- Apply the table to `sessions_api`, `approvals_api`, both settings APIs and `room.api`, including
  history, summaries, previews and direct requests. Check the same session and account revision
  before returning slow reads and before each stream emission, including idle heartbeats. Close on
  any loss of access. Never keep a lock across stream waits or provider I/O.
- Keep configured sessions and grant-checked registrations in the existing registry. Continue to
  read owner-checked transcripts and filtered Codex endpoints through the adapters. Sends and
  approvals stay off by default. Require all current session, peer, prompt, receipt and provider
  checks. Terminal-only decisions and read-only bridges stay that way. Bind deferred sends to
  account, device and target generation. Recheck all three at dequeue, cancel on loss and never
  retry uncertain delivery.
- Map both posting roles to the existing human operator principal with a stable account ID. Scope
  duplicate keys and the five-post minute budget by person across devices. Authorize before duplicate
  lookup. Preserve the room transaction, fanout, mentions, triggers, wake limits and receipts.
  Socket members still prove identity through `members.principal` and follow the member pipeline.
  They acquire no browser or mailbox rights. Mail never enters the room store, queue or wake path.

## Mail sources and reads

The [source survey](../sources/index.md#v03-mail-room) supplies search and stale-result patterns
but no mailbox reader. Start with an explicit local export contract. The host configuration lists
zero or more mailbox pairs, each with an opaque ID, display label, expected owner and two dedicated
absolute directories for **New** and **Completed**. Each immediate regular UTF-8 text file is one
message. Its first line is the title and the remaining lines are plain text. The external producer
alone moves files between folders. Modification time supplies the displayed sort time. No inference
from transcript paths, registration roots, agent handles or room messages.

Validate distinct nonoverlapping local roots at startup, outside configuration, access, transcript
and application storage. Require trusted ownership and no untrusted writers. Pin directory identity.
Keep roots out of browser settings and previews. Never reuse a pair ID for a different source.
On every list and open, walk components relative to trusted directory descriptors without following
links, verify the opened directories against the pins and recheck ownership and permissions.
Accept only direct single-link regular files of the expected owner with the approved text suffix
`.txt`. Use read-only, nonblocking, no-follow opens and compare descriptor identity, size and
timestamps before and after reading. Refuse replacements, links, special files and unsupported
platforms where equivalent checks cannot be made. Grant the process read-only access. No mailbox
locks, indexes on disk, status flags or sidecar files. Filesystem access time is never mail status.

- `GET /api/mail` lists only allowed pairs and folder counts with last successful refresh time.
  `GET /api/mail/list` takes pair ID, status (all, new or completed), optional literal search and
  cursor. Check scope before touching disk. Search title and body case-insensitively in memory.
  Sort newest first with a stable opaque item ID as tie-breaker. Return title, ID, time and status
  in pages of 50. Bind cursors to account revision, pair, filter and snapshot. Restart on change.
- `GET /api/mail/item` takes a pair and opaque item ID. Resolve only through a short-lived bounded
  server map scoped to the authorized snapshot. Never accept paths or expose filenames. Recheck
  scope and file identity. A move or expired snapshot requires refresh, never a search elsewhere.
  Render title and body as text nodes with no active markup, remote resources or automatic links.
- Start with 1,000 directory entries per pair, 256 KiB per item, 8 MiB per scan and 128 search
  characters. Stop at limits. Mark incomplete results explicitly and suppress misleading totals.
  Isolate unavailable folders, distinguish empty from failed, and never advance the successful
  refresh time on failure. A concurrent producer move can require another scan.

## Page behavior

Use the v0.2 vendored Preact and htm modules, store and slots. Wait for `/api/me` before loading
navigation. Add a Mail entry through `menu:all` and a `view:mail` slot. Close the active chat stream
when entering Mail. Let the core reader own mail snapshots from ordinary GETs. Keep selection,
pair order, visible subset and filters in the mail view. Show counts, refresh time, explicit Refresh,
older results and a back action preserving the list. Discard responses for a previous identity,
folder, query or request generation. Mount no composer or approval controls in Mail.

Use the settings slot for people and devices. Hide unavailable actions everywhere. On sign-out,
expiry, identity change or revocation, close streams, abort requests and purge private views,
drafts, cursors and pending notifications across tabs. Broadcast invalidation without credentials,
recheck on focus and periodically while Mail is open. Keep private content out of persistent browser
storage. Device theme and text size may survive. Revocation stops future reads. It cannot erase
copies already seen.

## Build tasks

Each numbered item is one pull request in dependency order. Paths under `parlor_room/` use the
v0.2 layout. Use synthetic fixtures, temporary folders and local sockets throughout. Keep additional
account enrollment disabled until all conversation routes and deferred actions enforce the policy.

1. **deep — Version access state.** In `parlor_room/access.py`, `tests/test_access.py` and
   `docs/setup-and-recovery.md`, cover legacy reset, concurrent redemption, expiry, account limits,
   isolated revocation and the last-owner invariant.
2. **build — Protect enrollment.** In `parlor_room/server.py`, `parlor_room/access.py`,
   `parlor_room/audit.py`, `tests/test_enrollment.py` and `docs/security-model.md`, add owner
   bootstrap, throttling and audit fields. Test origin checks, limits and log redaction.
3. **deep — Require a principal at dispatch.** Update `parlor_room/routes.py`, `parlor_room/server.py`,
   `parlor_room/access.py`, `parlor_room/sessions_api.py`, `parlor_room/approvals_api.py`,
   `parlor_room/settings_api.py`, `parlor_room/room/api.py`, `parlor_room/room/settings_api.py`,
   `tests/test_routes.py`, `docs/architecture.md` and `docs/security-model.md`. Test every role,
   missing permissions, direct calls and revocation during history and streams.
4. **deep — Protect session data and queued work.** Change `parlor_room/sessions_api.py`,
   `parlor_room/sessions.py`, `parlor_room/snapshot.py`, `parlor_room/held_queue.py`,
   `parlor_room/approvals_api.py`, `tests/test_session_roles.py` and `docs/security-model.md`.
   Test viewer projections, cross-user controls, stale targets and revocation before dispatch.
5. **build — Attribute room posts.** Update `parlor_room/room/api.py`, `parlor_room/room/store.py`,
   `tests/test_room_accounts.py` and `docs/architecture.md`. Verify shared per-person limits,
   separate duplicate keys, unchanged member gates and zero wakes on refusal.
6. **deep — Expose account and device operations.** Add `parlor_room/access_api.py` and update
   `parlor_room/routes.py`, `parlor_room/server.py`, `tests/test_access_api.py`,
   `docs/architecture.md` and `docs/setup-and-recovery.md`. Enable targeted CLI enrollment.
   Test stale edits, self-escalation, device ownership and global recovery.
7. **build — Isolate browser identities.** Update `parlor_room/web/app.js`, `parlor_room/web/core/api.js`,
   `parlor_room/web/core/store.js`, `parlor_room/web/core/stream.js`, `parlor_room/web/composer/box.js`,
   `tests/test_identity.js` and `docs/using-the-page.md`. Test two tabs, account switching,
   viewer controls and late events after logout.
8. **build — Add people and device settings.** Use `parlor_room/web/settings/people.js`,
   `parlor_room/web/settings/index.js`, `tests/web_source.js`, `tests/test_people.js` and
   `docs/using-the-page.md`. Test role changes and losing one of two devices.
9. **deep — Validate and read mailbox pairs.** Use `parlor_room/site_config.py`,
   `parlor_room/config_store.py`, `parlor_room/mail.py`, `tests/test_mail.py` and
   `docs/configuration.md`. Test swapped roots, links, special files, bounds and unchanged
   contents, status and location after repeated reads.
10. **build — Serve scoped mail pages.** Add `parlor_room/mail_api.py` and update
    `parlor_room/routes.py`, `parlor_room/access_api.py`, `tests/test_mail_api.py`,
    `docs/architecture.md` and `docs/security-model.md`. Test counts, search, pagination,
    unauthorized IDs, moves, scope loss and absence of write routes.
11. **build — Mount the mail reader.** Use `parlor_room/web/mail/index.js`,
    `parlor_room/web/mail/mail.css`, `parlor_room/web/index.html`, `parlor_room/web/shell/index.js`,
    `parlor_room/web/modules.js`, `parlor_room/web/core/stream.js`,
    `parlor_room/web/core/store.js`, `parlor_room/web/settings/people.js`, `tests/web_source.js`,
    `tests/test_mail.js`, `docs/architecture.md` and `docs/using-the-page.md`. Test pair assignment, stale searches,
    hostile text, incomplete scans and returning to the room.
12. **mech — Document and smoke-test the upgrade.** Update `README.md`,
    `docs/setup-and-recovery.md` and `tests/test_multiuser.js`. Walk through first owner,
    second user, two devices, read-only browsing and independent revocation.
