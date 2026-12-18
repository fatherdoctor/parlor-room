# Zulip

[Project](https://github.com/zulip/zulip) · default branch `main` · pinned SHA [`571b0ad197af`](https://github.com/zulip/zulip/commit/571b0ad197af) · **take code**

**Stack** · [Python with Django, TypeScript browser modules, jQuery and Handlebars](https://github.com/zulip/zulip/blob/571b0ad197af/package.json#L51-L57)

**License** · [Apache-2.0](https://github.com/zulip/zulip/blob/571b0ad197af/LICENSE#L1-L5)

**Copyright for `NOTICE`** · [Copyright 2012–2015 Dropbox, Inc., 2015–2021 Kandra Labs, Inc., and contributors](https://github.com/zulip/zulip/blob/571b0ad197af/NOTICE#L1-L1)

Check the [third-party notice](https://github.com/zulip/zulip/blob/571b0ad197af/NOTICE#L15-L18) before extracting any separate dependency.

## Traps and agent text

The [block registry](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/markdown/__init__.py#L2284-L2298) and [inline rules](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/markdown/__init__.py#L2335-L2344) exclude raw HTML. [URL handling](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/markdown/__init__.py#L1356-L1402) adds a separate check. Keep the registries together if evaluating that parser. Scope browser stores to one organization. Server examples depend on Django transactions and permissions.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Sender authorization

**v0.5 Messages from another site · local action grants** · [`zerver/lib/mention.py:535-554`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/mention.py#L535-L554) · **L**

The group mention check handles an open group separately and otherwise evaluates the sender against a permission setting. It excludes cross-realm bots on that restricted path. Default to denial for partner requests and check explicit local grants even in public rooms.

**Dependencies** · Django group policy, user profiles and permission lookup

**Fit** · learn / learn / learn

## Reader privacy

**v0.2 Room · read receipts** · [`zerver/views/read_receipts.py:72-87`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/views/read_receipts.py#L72-L87) · **L**

The query excludes the author, inactive members, opt-outs and both directions of mute. It returns only eligible reader IDs. Keep delivery, read and agent acceptance separate.

**Dependencies** · [Message access and organization switch](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/views/read_receipts.py#L14-L24), Django UserMessage query

**Fit** · learn / learn / learn

## Thread counts

**v0.2 Room · threads and unread counts** · [`web/src/unread.ts:316-352`](https://github.com/zulip/zulip/blob/571b0ad197af/web/src/unread.ts#L316-L352) · **M**

The reducer groups counts and latest IDs by subscribed stream and topic. Excluded streams do not contribute to the displayed total. Key threads by stable IDs and purge lost access.

**Dependencies** · Nested message sets, sub_store and stream_data

**Fit** · adapt / adapt / adapt

## Mention identity

**v0.2 Reply controls · Mentions only · v0.5 Choose who participates** · [`zerver/lib/mention.py:468-484`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/mention.py#L468-L484) · **M**

The resolver distinguishes name lookup from explicit ID lookup. Its candidate set can include code and escaped mentions. Parse final text before deduplicating wakes by message and active target ID.

**Dependencies** · Resolved name and user ID maps

**Fit** · adapt / adapt / adapt

## Mention suggestions

**v0.2 Room · Mentions only · v0.5 Choose who participates** · [`web/src/composebox_typeahead.ts:629-647`](https://github.com/zulip/zulip/blob/571b0ad197af/web/src/composebox_typeahead.ts#L629-L647) · **M**

The query distinguishes silent mentions and passes group and broadcast options to its search. Filter to confirmed active members first. Exclude broad mentions from automatic wakes.

**Dependencies** · Person suggestion engine and stream and topic context

**Fit** · adapt / adapt / adapt

## Sender filter

**v0.2 Mute controls** · [`web/src/muted_users.ts:16-49`](https://github.com/zulip/zulip/blob/571b0ad197af/web/src/muted_users.ts#L16-L49) · **M**

A map keys mute dates by user ID and filters copies of ID or person lists. Add scope, start and end times and derive the banner from the same local rule. Skip the [mark-as-read side effect](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/actions/muted_users.py#L15-L25).

**Dependencies** · Module Map and mute date helper

**Fit** · adapt / adapt / adapt

## Due work

**v0.2 Reply controls · Scheduled** · [`zerver/actions/scheduled_messages.py:431-465`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/actions/scheduled_messages.py#L431-L465) · **L**

The worker locks one due record that has neither succeeded nor failed. It refreshes state after an exception. Recheck limits, coalesce by agent and discard missed windows before release.

**Dependencies** · Django transaction, scheduled records, clock and sender

**Fit** · learn / learn / learn

## Retry information

**v0.2 Reply controls · v0.5 Two-site conversations · v0.6 Project discussions** · [`zerver/lib/rate_limiter.py:51-68`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/rate_limiter.py#L51-L68) · **L**

A request records remaining calls and the wait or reset interval per entity. An over-limit request returns an error with the wait. Combine sender, room and partner constraints and key assembly allowances by team and project.

**Dependencies** · Rate limit backend, request notes and RateLimitedError

**Fit** · learn / learn / learn

## Sign-in choice

**v0.3 Sign-in and roles** · [`zerver/views/auth.py:1001-1026`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/views/auth.py#L1001-L1026) · **L**

The view selects a second-factor flow when enabled. The [redirect check](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/views/auth.py#L967-L974) also requires verification in that mode. Apply checks on every protected request and log failed attempts without submitted values.

**Dependencies** · Django login view, authentication form and two-factor flow

**Fit** · learn / learn / learn

## Role changes

**v0.2 Action history · v0.3 Sign-in and roles** · [`zerver/actions/users.py:613-655`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/actions/users.py#L613-L655) · **L**

The action locks the profile, skips unchanged roles and records actor, subject, time and old and new values. It sends an update after commit. Keep an outcome field for rejected actions and omit message bodies.

**Dependencies** · Django profile lock, audit model and commit events

**Fit** · learn / learn / learn

## Single session removal

**v0.1 Private access · v0.3 Sign-in and roles** · [`zerver/lib/sessions.py:38-53`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/lib/sessions.py#L38-L53) · **L**

The helpers distinguish removal of one session from deletion across a user account. Index by account and device to avoid the global scan. Invalidate open views of the revoked session too.

**Dependencies** · Django session records and session engine

**Fit** · learn / learn / learn

## Explicit membership

**v0.5 Choose who participates · v0.6 Project discussions** · [`zerver/actions/user_groups.py:347-388`](https://github.com/zulip/zulip/blob/571b0ad197af/zerver/actions/user_groups.py#L347-L388) · **L**

The action expands member and group IDs into membership pairs and logs each pair. It also considers inherited access. Use only explicit local admissions and require bilateral confirmation before activation.

**Dependencies** · Django groups, stream metadata and audit records

**Fit** · learn / learn / learn

## Proposal tally

**v0.6 Project discussions** · [`web/src/poll_data.ts:261-283`](https://github.com/zulip/zulip/blob/571b0ad197af/web/src/poll_data.ts#L261-L283) · **M**

The projection returns the question, options, counts and current voter selection. Replace voter keys with authorized project seats. Record the final decision separately from the mutable tally.

**Dependencies** · PollData option map, voter keys and name formatter

**Fit** · adapt / adapt / adapt
