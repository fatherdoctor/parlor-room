# Hugging Face Chat UI

[Project](https://github.com/huggingface/chat-ui) · default branch `main` · pinned SHA [`cb524e11a5d6`](https://github.com/huggingface/chat-ui/commit/cb524e11a5d6) · **take code**

**Stack** · [SvelteKit, TypeScript, Tailwind and MongoDB](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/package.json#L41-L130)

**License** · [Apache-2.0](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/LICENSE#L1-L5)

**Copyright for `NOTICE`** · [Copyright 2018- The Hugging Face team. All rights reserved.](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/LICENSE#L1-L1)

## Traps and agent text

[Marked](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/utils/marked.ts#L346-L366) filters multimedia HTML and its [renderers](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/utils/marked.ts#L395-L416) check URLs. [MarkdownBlock](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/components/chat/MarkdownBlock.svelte#L14-L22) inserts token HTML. [CodeBlock](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/components/CodeBlock.svelte#L23-L35) can skip DOMPurify while highlighter output streams. Never extend that shortcut to agent HTML.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Settings validation

**v0.1 Setup and settings · First setup and Settings** · [`src/lib/server/settingsValidation.ts:9-52`](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/server/settingsValidation.ts#L9-L52) · **L**

The schema applies defaults and checks relationships between fields. The parser returns paths for invalid values. Use the same Python validation for preview and apply, with a separate role check.

**Dependencies** · Zod, SvelteKit errors and default values

**Fit** · learn / learn / learn

## Phone drawer

**v0.1 Live conversations · mobile layout and Compact messages** · [`src/lib/components/MobileNav.svelte:145-185`](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/components/MobileNav.svelte#L145-L185) · **M**

The gesture waits for enough movement before choosing an axis. It cancels on vertical motion so the list can scroll. Reuse that decision for timestamp reveals and reserve the screen edge for navigation.

**Dependencies** · Touch events, Svelte drag state and spring

**Fit** · adapt / adapt / adapt

## Text fallback

**v0.1 Live conversations · v0.5 Messages from another site** · [`src/lib/utils/markedLight.ts:29-41`](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/utils/markedLight.ts#L29-L41) · **S**

The function encodes five HTML characters. The [initial block](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/utils/markedLight.ts#L57-L72) preserves whitespace while rich output loads. Prefer textContent for plain DOM output and validate destinations separately.

**Dependencies** · String replacement only

**Fit** · adapt / adapt / adapt

## Copy code

**v0.1 Compact messages** · [`src/lib/components/CodeBlock.svelte:78-87`](https://github.com/huggingface/chat-ui/blob/cb524e11a5d6/src/lib/components/CodeBlock.svelte#L78-L87) · **M**

The button copies the raw source while the view shows highlighted code. Retain that separation in the phone action sheet. Leave the preview modal out.

**Dependencies** · Svelte copy button, raw text and a separate highlighted value

**Fit** · adapt / adapt / adapt
