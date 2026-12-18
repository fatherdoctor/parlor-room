# Alibaba ChatUI

[Project](https://github.com/alibaba/ChatUI) · default branch `master` · pinned SHA [`06c3126ad25a`](https://github.com/alibaba/ChatUI/commit/06c3126ad25a) · **take code**

**Stack** · [React, TypeScript and Less](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/package.json#L77-L88)

**License** · [MIT](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2020 Alibaba](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/LICENSE#L3-L3)

## Traps and agent text

[RichText](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/RichText/index.tsx#L12-L27) sanitizes supplied HTML with DOMPurify before React inserts it. [Global hooks](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/RichText/configDOMPurify.ts#L3-L29) adjust link attributes for every consumer of that instance. Keep sanitizer options under application control. Source styles such as [Bubble](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/Bubble/style.less#L1-L19) need Less conversion.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Return to text

**v0.1 Desktop composer** · [`src/components/Composer/index.tsx:191-228`](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/Composer/index.tsx#L191-L228) · **M**

The toggle closes competing panels and restores focus to the input on exit. It moves the caret to the end. Preserve a prior selection when returning to a draft.

**Dependencies** · React callback, voice state, accessory panel and input ref

**Fit** · adapt / adapt / adapt

## Receipt states

**v0.1 Input and receipts · v0.2 Room · v0.5 Two-site conversations** · [`src/components/MessageStatus/index.tsx:18-79`](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/MessageStatus/index.tsx#L18-L79) · **M**

The component delays the spinner and starts a timeout and automatic retry interval. Retain the visual delay but show uncertain delivery on timeout. Require a stable delivery ID before any retry.

**Dependencies** · React refs, effects, timers and retry callbacks

**Fit** · adapt / adapt / adapt

## Inline time

**v0.1 Compact messages** · [`src/components/Time/Time.tsx:1-18`](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/Time/Time.tsx#L1-L18) · **M**

A time element separates the machine value from the localized visible text. Substitute an ISO timestamp for the locale-specific attribute and position it on the first line.

**Dependencies** · React, locale provider and date parser

**Fit** · adapt / adapt / adapt

## Jump to latest

**v0.1 Chat and history · v0.2 Room** · [`src/components/BackBottom/index.tsx:12-33`](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/BackBottom/index.tsx#L12-L33) · **M**

The control switches between a jump label and singular or plural new-message counts. A mount callback lets the parent measure it. Reset counts only after the relevant messages become visible.

**Dependencies** · React effect, local Button and Icon, locale provider

**Fit** · adapt / adapt / adapt

## Rich text boundary

**v0.5 Messages from another site** · [`src/components/RichText/index.tsx:12-27`](https://github.com/alibaba/ChatUI/blob/06c3126ad25a/src/components/RichText/index.tsx#L12-L27) · **M**

One component sanitizes supplied HTML at the insertion point. It accepts caller options and forwards other props. For partner content fix those options locally and keep the origin label outside the body.

**Dependencies** · React forwardRef, clsx and configured DOMPurify

**Fit** · adapt / adapt / adapt
