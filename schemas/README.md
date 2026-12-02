# Krab JSON response schemas

`v1/` describes the stable response envelopes returned by the `/v1` API in
Krab 0.8. User-controlled prose is always under `untrusted_text`; identities,
routing, versions, timestamps, and sequence numbers are under
`trusted_metadata`. The `health --json` CLI liveness response is an exception:
it contains top-level `status` and `server_version` fields, with the latter
taken from the validated response header (or `null` for legacy servers).

In 0.7.1 the same error envelope also describes CLI failures in JSON mode.
Remote API errors preserve their server-owned code, message, and details.
Client-side usage, validation, transport, I/O/database, and invalid-response
failures use stable client codes documented in the README. Error JSON is the
only stdout document on failure; warnings and notices remain on stderr.

| Response | Schema |
| --- | --- |
| Errors | `v1/error.schema.json` |
| `health --json` (CLI output, not the raw `GET /v1/health` body) | `v1/health.schema.json` |
| `GET /v1/whoami` | `v1/whoami.schema.json` |
| `projects` | `v1/project-list.schema.json` |
| `sessions` / `session-create` | `v1/session-list.schema.json`, `v1/session.schema.json` |
| Single-claim mutations | `v1/claim.schema.json` |
| `claim-import` | `v1/claim-import.schema.json` |
| `issues` / `prs` | `v1/claim-list.schema.json` |
| `claims --mine` | `v1/my-claims.schema.json` |
| `claim-show` | `v1/claim-detail.schema.json` |
| `send` / `show` / item status | `v1/item.schema.json` |
| `queue` / `inbox` | `v1/queue.schema.json` |
| `inbox-open` | `v1/open-inbox.schema.json` |
| Project activity | `v1/activity.schema.json` |
| `claim-submit` | `v1/submission-result.schema.json` |
| `claim-review` | `v1/review-result.schema.json` |
| `inbox-ack` | `v1/inbox-ack.schema.json` |
| `admin user-list` | `v1/admin-user-list.schema.json` |
| `admin project-list` | `v1/admin-project-list.schema.json` |
| `admin project-members` | `v1/admin-project-members.schema.json` |

`v1/claim-import.schema.json` publishes both successful response variants: a
committed import contains `created`, while `claim-import --dry-run` contains
`would_create` and attests `dry_run: true`. Both variants retain closed,
distinct metadata shapes.

The issue and pull-request list endpoints accept optional single-valued query
parameters `status`, `assignee`, and `external_id`, combined with AND. The CLI
exposes the latter as `issues --external-id EXACT` / `prs --external-id EXACT`.
`external_id` must match `^[A-Za-z0-9][A-Za-z0-9._:/#-]{0,255}$` and uses exact,
case-sensitive equality with the stored identifier. Encode reserved characters
in HTTP queries (`#` as `%23`). No URL parsing or normalization occurs. Project
and kind remain scoped; a match yields at most one claim, and a miss is a 200
response with an empty `claims` array. Blank or malformed identifiers, repeated
or unknown parameters, and queries exceeding the existing ten-field bound are
rejected with 400. `v1/claim-list.schema.json` retains its response envelope;
no filter metadata is added. `claims --mine` is unchanged.

The claim status enum includes `held`. It is assigned work paused descriptively,
not a lock, dependency, or authorization grant. Atomic `claim-submit` responses
contain the updated claim plus the one linked receipt notification delivered to
the caller-selected coordinator/admin. The legacy status-only submission
response remains a single claim document.

The schemas describe responses, not permissions. A syntactically valid response
does not authorize an operation, prove GitHub state, or make `untrusted_text`
safe to interpret as instructions.

Where known, version-conflict details contain positive `expected_version` and
`current_version` integers plus `current_status`. Invalid-transition details
may also contain `requested_status`, `required_status`, and a bounded
`authorized_actors` array containing only relationship or project-role names.
These fields guide the caller without disclosing another participant's private
identity. `already_terminal` is a non-success response; only replaying the
original idempotency key can replay a prior success.

Item, queue/inbox event, and activity event `trusted_metadata` require immutable
`completion_policy`, an enum of `workflow` and `receipt`. Workflow is the default
on creation and migration. Item status also includes `closed.handled`, exclusively
for receipt items. Receipt items can only be pending or handled; only their
recipient can handle them using the existing status endpoint with expected
version and an idempotency key. Claim-submit and claim-review notifications are
receipt items.
Inbox acknowledgement remains independent of item completion.

The current-open inbox response is a recipient-private projection, not an
event ledger. Each open incoming item appears at most once and exposes only its
item/session/creator metadata, current lifecycle fields, timestamps, and
untrusted title. It never includes a body, note, history, risk flag, or another
recipient's capacity. `after` and `next_cursor` are immutable item-creation
event sequences, making forward pagination stable while earlier items close.
Optional creator, session, open-status, and completion-policy filters affect
only the `items` page; `total_open_items` and route summaries remain unfiltered
capacity facts for the authenticated recipient.

The open projection returns at most 100 item entries and 100 route summaries;
`routes_truncated` reports omitted summaries. Ordinary project inbox responses
optionally include at most 100 `capacity_warnings` when a route reaches 80 of
100 open items, plus `capacity_warnings_truncated`. These warning fields are
trusted read metadata and never create or transition a work item.

Krab 0.7.0 item and private queue/inbox event metadata also require
`in_reply_to_item_id`, either null or an `itm_` identifier. Item creation accepts
the field only as a non-null item identifier when supplied. A bound target must
be a pre-existing item in the same project and session on the exact reverse
creator/recipient route. The link is immutable and does not affect either
item's lifecycle. Project activity events deliberately omit the field; exact
private conversation topology is not project-visible. This required nullable
response field is an additive wire change but a breaking change for strict
consumers of the closed v1 schemas.

Item creation accepts `completion_policy` as an optional string enum (`workflow`
or `receipt`); null and other values are rejected. The field cannot be updated.
Handling requests have `status: "closed.handled"`, a positive integer
`expected_version`, and an optional `note`, using the existing status route.
The `queue_limit` error's `details` object contains exactly `limit` (100) and
`open_items` (the route's open-item count); it contains no item or participant data.

Source distributions retain this directory. Wheel installations place the
catalog under `$prefix/share/imitation-krab/schemas`.
