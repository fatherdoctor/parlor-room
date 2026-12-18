# OpenClaw

[Project](https://github.com/openclaw/openclaw) · default branch `main` · pinned SHA [`45efc6cf1bad`](https://github.com/openclaw/openclaw/commit/45efc6cf1bad) · **take code**

**Stack** · [SolidJS, TypeScript and gateway client in ui/](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/package.json#L37-L56)

**License** · [MIT](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/LICENSE#L1-L14)

**Copyright for `NOTICE`** · [Copyright (c) 2026 OpenClaw Foundation](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/LICENSE#L3-L3)

## Traps and agent text

[MarkdownIt](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/components/markdown-parser.ts#L125-L134) enables HTML. A [DOMPurify instance](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/components/markdown-sanitizer.ts#L408-L429) uses cached options and an attribute hook at the [render boundary](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/components/markdown.ts#L168-L182). The [tag list](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/components/markdown-sanitizer.ts#L1-L24) includes buttons. Keep agent output inert and isolate sanitizer state from controls.

[Feature index and effort scale](../index.md) · Fit below follows React / Preact / plain JS.

## Settings preview

**v0.1 Setup and settings · Ask an agent** · [`ui/src/pages/config/view-diff.ts:10-87`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/config/view-diff.ts#L10-L87) · **S**

The comparison collects paths and old and new values with depth, node and change limits. The [display filter](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/config/view-diff.ts#L150-L176) also checks sensitive parent paths. Compare only safe fields and block Apply on an incomplete preview.

**Dependencies** · Plain records, array comparison and traversal limits

**Fit** · adapt / adapt / adapt

## Resolve once

**v0.2 Permission prompts** · [`ui/src/app/exec-approval.ts:270-310`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/app/exec-approval.ts#L270-L310) · **M**

A decision carries the request ID and kind. A matching resolution event identifies the prompt to retire in each window. Treat [stale and expired decisions](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/app/exec-approval.ts#L336-L371) as a reason to refresh the recorded result.

**Dependencies** · Gateway request client, event parsers and prompt IDs

**Fit** · adapt / adapt / adapt

## Outcome labels

**v0.2 Action history** · [`ui/src/pages/approvals/approval-history-row.tsx:13-46`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/approvals/approval-history-row.tsx#L13-L46) · **S**

The tables distinguish outcomes from causes such as timeout and restart. Keep the [status and time](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/approvals/approval-history-row.tsx#L113-L121) and omit the [command text](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/approvals/approval-history-row.tsx#L48-L52). Accept only metadata from the server.

**Dependencies** · Gateway status types and translation keys

**Fit** · adapt / adapt / adapt

## Grant shapes

**v0.5 Messages from another site · local action grants** · [`ui/src/app/exec-approval.ts:123-154`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/app/exec-approval.ts#L123-L154) · **M**

The parser distinguishes a participant and tool from a standing grant or message audience. This models a display schema only. Require a separate local rule for each sender, project and action before every use.

**Dependencies** · Record guards and typed approval scopes

**Fit** · adapt / adapt / adapt

## Reconnect retry

**v0.1 Chat and history · v0.5 Two-site conversations** · [`ui/src/pages/chat/chat-outbox-retry.ts:17-73`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/chat/chat-outbox-retry.ts#L17-L73) · **M**

The scheduler keeps one timer per key and checks the connection generation before it wakes. A retry delay has an upper bound. Never shorten a partner limit or infer that an unacknowledged send failed.

**Dependencies** · Per-client WeakMap, retryable gateway error and backoff helper

**Fit** · adapt / adapt / adapt

## Connection check

**v0.4 Remote sessions · v0.5 Two-site conversations** · [`ui/src/api/gateway-browser-socket.ts:45-84`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/api/gateway-browser-socket.ts#L45-L84) · **M**

The probe distinguishes denied access from a live or unavailable service and rejects redirects. Use a local status endpoint for enrolled hosts. Show trust, last contact and affected sessions separately.

**Dependencies** · Same-origin health route, URL helper, fetch and AbortSignal

**Fit** · adapt / adapt / adapt

## Removal preview

**v0.1 Private access · v0.4 Remote sessions** · [`ui/src/pages/access/member-devices.tsx:23-83`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/access/member-devices.tsx#L23-L83) · **L**

A confirmation row previews the affected devices and hides controls for a read-only user. Its graph permits cascading removal. Parlor should revoke just the selected device and preserve independent sessions.

**Dependencies** · Solid signals, member graph, presence and removal count

**Fit** · learn / learn / learn

## Role picker

**v0.3 Sign-in and roles · v0.6 Project discussions** · [`ui/src/pages/access/role-picker.tsx:7-29`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/access/role-picker.tsx#L7-L29) · **M**

The picker checks a selected value against grantable roles before it calls the handler. Limit choices to owner, operator and viewer. The server must still authorize each change.

**Dependencies** · Solid Picker, [grantableRoles](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/access/people-roles.ts#L50-L52) and protocol role list

**Fit** · adapt / adapt / adapt

## Invitation lifetime

**v0.5 Choose who participates** · [`ui/src/pages/access/invites.ts:27-54`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/pages/access/invites.ts#L27-L54) · **L**

An invitation binds audience, role, expiry and single use before registration. Reuse the pending admission sequence with local agent IDs. Parlor still needs both sites to reserve a unique handle.

**Dependencies** · Owner signing, identity protocol and authority service

**Fit** · learn / learn / learn

## Reset display

**v0.1 Usage header** · [`ui/src/lib/provider-usage-format.ts:4-20`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/lib/provider-usage-format.ts#L4-L20) · **M**

The helper suppresses invalid or past reset values. It supplies both an exact date and a relative label. Preserve the sample time independently.

**Dependencies** · UsageWindow and relative and absolute date formatters

**Fit** · adapt / adapt / adapt

## Stale changes

**Unscheduled Model selection and Permission mode** · [`ui/src/lib/sessions/session-model-overrides.ts:67-139`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/lib/sessions/session-model-overrides.ts#L67-L139) · **M**

A token and revision prevent an old completion from overwriting a later choice. The helper publishes a provisional override. Keep that value pending outside the confirmed header until the session agrees.

**Dependencies** · Session mutation host, patch map and connection scope

**Fit** · adapt / adapt / adapt

## Planned windows

**v0.2 Reply controls and Mute controls** · [`ui/src/lib/cron/form-schedule.ts:13-36`](https://github.com/openclaw/openclaw/blob/45efc6cf1bad/ui/src/lib/cron/form-schedule.ts#L13-L36) · **M**

The form preserves the original instant when local text stays unchanged. Otherwise it parses the edited time in the device zone. Use the room zone for schedules and test both daylight-saving transitions.

**Dependencies** · Intl, Date and a zone-aware ISO parser

**Fit** · adapt / adapt / adapt
