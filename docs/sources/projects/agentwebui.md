# AgentWebUI

[Project](https://github.com/HackersHostel/AgentWebUI) · default branch `main` · pinned SHA [`8a8bc23434d2`](https://github.com/HackersHostel/AgentWebUI/commit/8a8bc23434d2) · **take code**

**Stack** · [Python, Preact with htm, browser ES modules and CSS](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/pyproject.toml#L13-L13)

**License** · [MIT](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2026 HackersHostel](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/LICENSE#L3-L3)

## Traps and agent text

The [browser entry](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/lib.js#L1-L5) re-exports hooks from a vendor bundle. Keep that bundle and its separate licenses outside the extraction. The [inline renderer](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/markdown.js#L4-L38) escapes text before adding tags. Its URL rules also permit mail links, some data images and optional local resolution. The [resolver](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/markdown.js#L83-L87) is module state. Omit it and remote images for agent output.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Theme colors

**v0.1 Light and dark themes** · [`agentwebui/static/css/tokens.css:17-57`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/css/tokens.css#L17-L57) · **S**

The base rule defines surface, text, code and status colors with a dark color scheme. The light class overrides that palette. Use local system font fallbacks and exclude the preceding font assets.

**Dependencies** · An app root with the app and optional light classes

**Fit** · as is / as is / as is

## Contrast ratio

**v0.1 Light and dark themes** · [`agentwebui/static/js/prefs.js:43-47`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/prefs.js#L43-L47) · **S**

The helpers expand short hex colors and calculate relative luminance. Use the ratio to check a chosen accent against its background.

**Dependencies** · Math and hex RGB strings

**Fit** · as is / as is / as is

## Device preferences

**v0.1 Setup and settings · This device** · [`agentwebui/static/js/prefs.js:81-110`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/prefs.js#L81-L110) · **M**

The handler resolves system appearance and updates density, font size and browser chrome. It persists patches and listens for system changes. Limit updates to owned properties because this code resets the root style and can fetch fonts.

**Dependencies** · matchMedia, preference tables, store and local adapter

**Fit** · adapt / adapt / adapt

## Voice or Send

**v0.1 Desktop composer** · [`agentwebui/static/js/composer.js:145-152`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/composer.js#L145-L152) · **S**

The empty idle composer shows Voice when supported and switches to Send with text or files. During a reply it substitutes Stop. Adapt the [keyboard path](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/composer.js#L92-L101) to keep Stop separate from both delivery actions.

**Dependencies** · htm, Preact, dictation state and turn actions

**Fit** · adapt / adapt / adapt

## Composer height

**v0.1 Desktop composer** · [`agentwebui/static/js/composer.js:39-44`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/composer.js#L39-L44) · **S**

The effect clears the old height before it measures scrollHeight. It caps growth in two layouts so deleting text also shrinks the field.

**Dependencies** · useLayoutEffect, textarea ref and text state

**Fit** · as is / as is / adapt

## Session toolbar

**v0.1 Add agent and Live conversations · Unscheduled Model selection and Permission mode** · [`agentwebui/static/js/composer.js:197-257`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/composer.js#L197-L257) · **L**

The toolbar distinguishes waiting, working and connected sessions. It hides locked controls and disables model changes during a reply. Drive it from a confirmed session snapshot.

**Dependencies** · Preact hooks, htm, config store, logo and menu components

**Fit** · adapt / adapt / learn

## Confirmed mode

**Unscheduled Permission mode and Model selection** · [`agentwebui/static/js/actions.js:312-348`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/actions.js#L312-L348) · **M**

The mode action waits for the response and checks the selected chat before updating it. The model action paints an optimistic value and rolls back on error. Use the mode sequence for both controls and verify the returned value.

**Dependencies** · API wrapper, active chat store, live cache and toast

**Fit** · adapt / adapt / adapt

## Prompt review

**v0.2 Permission prompts** · [`agentwebui/static/js/choices.js:39-77`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/static/js/choices.js#L39-L77) · **L**

The component advances through questions and displays a review step for multiple answers. It marks completion before acknowledgement. Use this layout only for trusted structured prompts and let the server settle both windows.

**Dependencies** · Preact hooks, htm, parseChoices, Question and answerText

**Fit** · adapt / adapt / learn

## Explicit ACP start

**Unscheduled Start agents through ACP** · [`agentwebui/acp.py:281-313`](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/acp.py#L281-L313) · **L**

The launcher serializes process creation and negotiates capabilities before [session selection](https://github.com/HackersHostel/AgentWebUI/blob/8a8bc23434d2/agentwebui/acp.py#L328-L361). It can create a new session after a failed reload. Require explicit Start, stop on failed Attach and omit advertised filesystem capabilities.

**Dependencies** · Python asyncio, Agent specification, RPC and session registry

**Fit** · learn / learn / learn
