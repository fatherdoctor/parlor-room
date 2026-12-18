# The Lounge

[Project](https://github.com/thelounge/thelounge) · default branch `master` · pinned SHA [`70db8bcb6faf`](https://github.com/thelounge/thelounge/commit/70db8bcb6faf) · **take code**

**Stack** · [Vue 3, TypeScript, CSS and Node IRC server](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/package.json#L46-L137)

**License** · [MIT](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2016 All contributors to The Lounge](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/LICENSE#L3-L3) and [Copyright (c) 2014 · exact attribution in LICENSE L4](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/LICENSE#L4-L4)

## Traps and agent text

[IRC parsing](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/js/helpers/parse.ts#L96-L159) produces Vue text children and explicit link nodes instead of accepting Markdown HTML. Validate href values separately. Socket listeners mutate a shared store, so scope each callback to the active room and connection.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Drawer CSS

**v0.1 Live conversations · mobile layout** · [`client/css/style.css:2808-2853`](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/css/style.css#L2808-L2853) · **S**

An overlay fades in as the sidebar translates into view. Drag state suspends transitions. Replace fixed widths and selectors and restore keyboard focus on close.

**Dependencies** · [Mobile media query](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/css/style.css#L2775-L2776), viewport classes and color variables

**Fit** · adapt / adapt / adapt

## Older messages

**v0.1 Chat and history** · [`client/components/MessageList.vue:128-161`](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/components/MessageList.vue#L128-L161) · **M**

The request uses the first message owned by this channel as its cursor. It skips cross-posted display rows. Preserve the [scroll offset after layout](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/components/MessageList.vue#L305-L317) and deduplicate IDs on receipt.

**Dependencies** · Channel IDs, socket, store and IntersectionObserver

**Fit** · adapt / adapt / adapt

## Room badge

**v0.2 Room · navigation and unread counts** · [`client/components/Channel.vue:3-16`](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/components/Channel.vue#L3-L16) · **M**

The row shows availability and unread count together. Muting suppresses the highlight while preserving the count. Never infer a delivery acknowledgement from the badge.

**Dependencies** · Vue channel props, StatusIcon and [count formatter](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/js/helpers/roundBadgeNumber.ts#L1-L7)

**Fit** · adapt / adapt / adapt

## Mute scope

**v0.2 Mute controls** · [`client/js/socket-events/mute_changed.ts:5-19`](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/js/socket-events/mute_changed.ts#L5-L19) · **M**

A lobby update fans out to ordinary channels while a channel update touches just one. Translate those scopes to groups and rooms. Explicitly exempt private sessions and enforce expiry on the server.

**Dependencies** · Socket event, store lookup and channel types

**Fit** · adapt / adapt / adapt

## Stale results

**v0.3 Read-only mail · filters** · [`client/js/socket-events/search.ts:4-28`](https://github.com/thelounge/thelounge/blob/70db8bcb6faf/client/js/socket-events/search.ts#L4-L28) · **M**

The handler matches network, channel, offset and term before it appends results. Discard late pages after a folder change. Add a request generation for repeat queries.

**Dependencies** · Socket callback, pending-query store and result mutations

**Fit** · adapt / adapt / adapt
