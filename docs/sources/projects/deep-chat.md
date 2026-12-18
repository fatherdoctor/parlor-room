# Deep Chat

[Project](https://github.com/OvidijusParsiunas/deep-chat) · default branch `main` · pinned SHA [`f5916a1fb5fc`](https://github.com/OvidijusParsiunas/deep-chat/commit/f5916a1fb5fc) · **take code**

**Stack** · [TypeScript Web Component, DOM classes and CSS](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/deepChat.ts#L291-L291)

**License** · [MIT](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2024 · exact attribution in LICENSE L3](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/LICENSE#L3-L3)

## Traps and agent text

[Remarkable configuration](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/messages/remarkable/remarkableConfig.ts#L41-L78) includes an HTML-off path but accepts custom options and global plugins. Its [link validator](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/messages/remarkable/remarkableConfig.ts#L81-L99) blocks selected schemes. [Rendered Markdown](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/messages/messagesBase.ts#L305-L312) reaches innerHTML directly. Keep plugin output and the separate [HTML path](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/messages/messages.ts#L403-L411) away from untrusted text.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Literal paste

**v0.1 Input and receipts** · [`component/src/views/chat/input/textInput/pasteUtils.ts:1-10`](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/input/textInput/pasteUtils.ts#L1-L10) · **S**

The handler reads plain clipboard text and escapes markup before converting line breaks. For a textarea insert the original string with setRangeText. Avoid the insertHTML command.

**Dependencies** · ClipboardEvent and an editable DOM selection

**Fit** · adapt / adapt / adapt

## Attachment removal

**Unscheduled Attachments** · [`component/src/views/chat/input/fileAttachments/fileAttachmentTypes/fileAttachmentsType.ts:115-165`](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/input/fileAttachments/fileAttachmentTypes/fileAttachmentsType.ts#L115-L165) · **M**

Each preview keeps a reference to its file and remove control. Removal checks identity, stops playback and revalidates. Require explicit consent before replacing a file at the count limit.

**Dependencies** · Attachment array, DOM helpers, audio cleanup and validation callback

**Fit** · adapt / adapt / adapt

## Hidden arrivals

**v0.1 Chat and history · v0.2 Room** · [`component/src/views/chat/messages/scrollButton.ts:131-169`](https://github.com/OvidijusParsiunas/deep-chat/blob/f5916a1fb5fc/component/src/views/chat/messages/scrollButton.ts#L131-L169) · **M**

The widget tracks off-screen message elements or shows a jump button at a scroll threshold. It suppresses updates during its own scroll. Clear observations on room switches and keep read receipts separate.

**Dependencies** · MessagesBase, ElementUtils, observer and widget styles

**Fit** · adapt / adapt / adapt
