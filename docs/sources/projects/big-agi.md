# big-AGI

[Project](https://github.com/enricoros/big-AGI) · default branch `main` · pinned SHA [`0458ba3dcc71`](https://github.com/enricoros/big-AGI/commit/0458ba3dcc71) · **take pattern**

**Stack** · [React, Next.js, TypeScript, Joy UI and Zustand](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/package.json#L48-L92)

**License** · [MIT](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2023-2026 · exact attribution in LICENSE L3](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/LICENSE#L3-L3)

## Traps and agent text

[CustomMarkdownRenderer](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/modules/blocks/markdown/CustomMarkdownRenderer.tsx#L124-L151) uses ReactMarkdown with math, task and [URL transforms](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/modules/blocks/markdown/CustomMarkdownRenderer.tsx#L48-L52). This path has no general DOMPurify step. The [interactive HTML preview](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/modules/blocks/code/code-renderers/RenderCodeHtmlIFrame.tsx#L43-L53) deliberately retains scripts for a sandbox. Exclude that path. Beam tracks parallel model outputs without providing room authorization.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Targeted stop

**v0.1 Live conversations · v0.2 Room** · [`src/modules/beam/scatter/beam.scatter.ts:116-135`](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/modules/beam/scatter/beam.scatter.ts#L116-L135) · **M**

The running record associates a model, message and abort controller with one ray ID. Stop clears only that controller and changes running status to aborted. Bind the action to both session and turn IDs.

**Dependencies** · Beam state, abortWithReason and a controller per output

**Fit** · learn / learn / learn

## Pending responses

**v0.2 Room · v0.6 Project discussions** · [`src/modules/beam/gather/beam.gather.inputs.ts:28-41`](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/modules/beam/gather/beam.gather.inputs.ts#L28-L41) · **M**

The selector separates usable replies from the number still in progress. A [store subscription](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/modules/beam/gather/beam.gather.inputs.ts#L54-L76) settles on completion, early merge or cancel. Never treat completion as a vote.

**Dependencies** · Beam message shape, completion and content predicates

**Fit** · learn / learn / learn

## Message actions

**v0.1 Compact messages** · [`src/apps/chat/components/message/ChatMessageMenu.tsx:314-329`](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/apps/chat/components/message/ChatMessageMenu.tsx#L314-L329) · **L**

The menu exposes speech when a handler exists and disables it during pending work. It offers Copy independently. Keep first-line actions on desktop and open the same actions on phone tap.

**Dependencies** · Joy UI menu, icons, speech and [copy callbacks](https://github.com/enricoros/big-AGI/blob/0458ba3dcc71/src/apps/chat/components/message/ChatMessageMenu.tsx#L179-L195)

**Fit** · learn / learn / learn
