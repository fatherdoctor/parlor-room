# nanobot

[Project](https://github.com/HKUDS/nanobot) · default branch `main` · pinned SHA [`2684698ff7fe`](https://github.com/HKUDS/nanobot/commit/2684698ff7fe) · **take code**

**Stack** · [Python, React 18, TypeScript, Vite and Tailwind](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/package.json#L48-L94)

**License** · [MIT](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2025-present · exact attribution in LICENSE L3](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/LICENSE#L3-L3)

## Traps and agent text

Extract helpers without the React tree. [Markdown normalization](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/components/MarkdownTextRenderer.tsx#L330-L336) keeps a restricted subset of inline markup and details. [Protocol checks](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/components/MarkdownTextRenderer.tsx#L378-L394) feed [Streamdown](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/components/MarkdownTextRenderer.tsx#L1003-L1015). Keep local file actions out of partner messages. Clear per-account storage at sign-out.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Draft ownership

**v0.1 Input and receipts · Add agent** · [`webui/src/lib/composer-draft.ts:147-185`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/composer-draft.ts#L147-L185) · **M**

The store remembers the exact serialized draft this tab last saw. It removes that value only if storage still matches. Pair [discard and restore](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/composer-draft.ts#L269-L315) with an acknowledged send to protect later edits.

**Dependencies** · Map, localStorage, scoped keys and pending write registry

**Fit** · adapt / adapt / adapt

## System theme

**v0.1 Light and dark themes** · [`webui/src/hooks/useTheme.ts:17-46`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/hooks/useTheme.ts#L17-L46) · **S**

The helpers accept two explicit preferences and fall back to the system on invalid or unavailable storage. They toggle a single class and the browser color. Omit the React context declaration.

**Dependencies** · localStorage, root class and theme-color meta element

**Fit** · adapt / adapt / adapt

## Accessible counters

**v0.1 Usage header** · [`webui/src/lib/usage-number.ts:26-50`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/usage-number.ts#L26-L50) · **S**

The helper caches number and date formatters per locale. Pair the compact visible value with exact digits for accessible text.

**Dependencies** · Intl, a per-locale cache and COMPACT_THRESHOLD

**Fit** · adapt / adapt / adapt

## Meter sample

**v0.1 Usage header** · [`webui/src/components/thread/useThreadUsage.ts:8-32`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/components/thread/useThreadUsage.ts#L8-L32) · **S**

A reverse scan skips invalid counts and stops at compaction. It returns an estimate flag or no value at that boundary. Carry the provider and sample time separately.

**Dependencies** · An ordered array of usage snapshots

**Fit** · adapt / adapt / adapt

## Coalesce requests

**v0.1 Queue for the next turn · v0.2 Reply controls · Scheduled and Paused** · [`webui/src/components/thread/useQueuedPrompt.ts:46-81`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/components/thread/useQueuedPrompt.ts#L46-L81) · **M**

The merge keeps the first identity, deduplicates session mentions and shifts attachment offsets. A pause on either prompt survives. Before [enqueue](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/components/thread/useQueuedPrompt.ts#L357-L383), partition by agent and window and discard expired requests.

**Dependencies** · Typed prompts, mention maps and mergeDraftQuotes

**Fit** · adapt / adapt / adapt

## Mention edits

**v0.2 Room · v0.5 Choose who participates** · [`webui/src/lib/composer-mention-text.ts:82-123`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/composer-mention-text.ts#L82-L123) · **M**

The editor maps visible labels back to stable text ranges. Partial deletion removes a whole token and a canceled composition preserves its raw value. Replace capability tokens with confirmed member IDs.

**Dependencies** · [Raw and display ranges](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/composer-mention-text.ts#L35-L53), changedTextRange and replaceRange

**Fit** · adapt / adapt / adapt

## Local search

**v0.3 Read-only mail · filters** · [`webui/src/lib/loaded-message-search.ts:5-47`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/loaded-message-search.ts#L5-L47) · **M**

The search walks visible messages backward within each group and skips activity records. It caches folded text and returns a preview without a write. Use immutable, authorized mail rows in newest-first group order.

**Dependencies** · Message projection, WeakMap caches and a normalized query

**Fit** · adapt / adapt / adapt

## Host grouping

**v0.1 Add agent · v0.4 Remote sessions** · [`webui/src/lib/remote-instances.ts:43-58`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/remote-instances.ts#L43-L58) · **S**

The helper groups connections by instance and prefers the current, connected or still authorized profile in order. Show alternate paths under one host. Check authorization independently for each chat.

**Dependencies** · Map, Date.now and profile records

**Fit** · adapt / adapt / adapt

## Notification eligibility

**v0.2 Mute controls · notifications** · [`webui/src/lib/browser-notifications.ts:103-138`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/webui/src/lib/browser-notifications.ts#L103-L138) · **M**

The sender checks visibility again after the worker becomes available. It reads preview consent before including detail. Recheck mute scope there too and keep the fallback body generic.

**Dependencies** · Preferences, Notification API, service worker and document visibility

**Fit** · adapt / adapt / adapt

## Release tag check

**v0.1 Release checks** · [`.github/workflows/publish-pypi.yml:76-85`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/.github/workflows/publish-pypi.yml#L76-L85) · **M**

The workflow validates the final tag and resolves its commit. It checks the triggering revision on workflow runs. Require equality with the reviewed snapshot even on a manual release.

**Dependencies** · Git, Actions event, GitHub CLI and jq

**Fit** · learn / learn / learn

## ACP session isolation

**Unscheduled Start agents through ACP** · [`tests/acp/test_v1_stdio.py:103-117`](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/tests/acp/test_v1_stdio.py#L103-L117) · **L**

The test negotiates the protocol and checks that the second session gets a different ID and no prior context. Its [server adapter](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/nanobot/acp/v1.py#L21-L35) requires initialization before creation. Use this as a test pattern alongside the launcher.

**Dependencies** · [Async child fixture](https://github.com/HKUDS/nanobot/blob/2684698ff7fe/tests/acp/test_v1_stdio.py#L56-L68), aiohttp test server and nanobot CLI

**Fit** · learn / learn / learn
