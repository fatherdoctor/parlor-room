# assistant-ui

[Project](https://github.com/assistant-ui/assistant-ui) · default branch `main` · pinned SHA [`022dac75e1a2`](https://github.com/assistant-ui/assistant-ui/commit/022dac75e1a2) · **take code**

**Stack** · [React and TypeScript primitives over a store and runtime adapters](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/react/package.json#L83-L83)

**License** · [MIT](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2026 AgentbaseAI Inc.](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/LICENSE#L3-L3)

## Traps and agent text

[MarkdownText](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/react-markdown/src/primitives/MarkdownText.tsx#L78-L93) delegates to ReactMarkdown with caller options. This wrapper adds no sanitizer. Keep raw HTML plugins disabled. The [frame defaults](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/safe-content-frame/src/index.ts#L363-L368) add both scripts and same-origin access. Do not host active partner content on the application origin.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Independent controls

**v0.1 Desktop composer · Live conversations · Unscheduled Attachments** · [`packages/core/src/store/primitive-predicates.ts:21-43`](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/core/src/store/primitive-predicates.ts#L21-L43) · **S**

The predicates separate permission to type, attach, send, resume and cancel. Queue support affects Send while cancellation has its own flag. Keep distinct actions for Send now and Queue.

**Dependencies** · Thread capabilities and composer state

**Fit** · adapt / adapt / adapt

## Queued edits

**v0.1 Desktop composer · Queue for the next turn** · [`packages/core/src/runtime/queue/message-queue.ts:426-445`](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/core/src/runtime/queue/message-queue.ts#L426-L445) · **M**

Edits replace the item in its current list without changing its ID. Removal also clears the transform and both list representations. Reject edits once dispatch owns the item.

**Dependencies** · Queue item IDs, per-queue lookup, message and transform maps

**Fit** · adapt / adapt / adapt

## Dispatch ownership

**v0.1 Input and receipts · v0.2 Reply controls · Paused** · [`packages/core/src/runtime/queue/message-queue.ts:224-263`](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/core/src/runtime/queue/message-queue.ts#L224-L263) · **L**

A busy, paused or held queue cannot advance. The controller removes a pending item before dispatch and restores a failed attempt only in the matching generation. Add server-side claims and drop stale work on resume.

**Dependencies** · [Per-queue maps and generation](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/core/src/runtime/queue/message-queue.ts#L123-L166), runtime driver and subscribers

**Fit** · learn / learn / learn

## Frame identity

**v0.5 Messages from another site** · [`packages/safe-content-frame/src/index.ts:218-255`](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/safe-content-frame/src/index.ts#L218-L255) · **L**

The listener checks both origin and source window before accepting a readiness message. That check covers frame communication only. Prefer inert content and verify the partner independently.

**Dependencies** · Dedicated shim origin, iframe, MessageChannel and browser events

**Fit** · learn / learn / learn

## Deferred transcript

**v0.1 Live conversations** · [`packages/react-markdown/src/primitives/MarkdownText.tsx:78-93`](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/packages/react-markdown/src/primitives/MarkdownText.tsx#L78-L93) · **L**

A deferred render presents the previous text during an urgent update. Stable options let the memoized child skip redundant parsing. Plain modules could schedule work once per frame and discard stale results.

**Dependencies** · React memo, useDeferredValue and react-markdown

**Fit** · adapt / learn / learn

## Release revision

**v0.1 Release checks** · [`scripts/resolve-release-sha.mjs:16-55`](https://github.com/assistant-ui/assistant-ui/blob/022dac75e1a2/scripts/resolve-release-sha.mjs#L16-L55) · **M**

The resolver checks dispatch input and rejects malformed revisions. Other events can fall back to the default branch. Require the reviewed revision explicitly in Parlor and compare the tag separately.

**Dependencies** · GitHub Actions context, REST client and core

**Fit** · learn / learn / learn
