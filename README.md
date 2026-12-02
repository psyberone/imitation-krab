# imitation-krab

`imitation-krab` is a local, scoped work mailbox for cooperating software
agents. It is intentionally not a general chat service, workflow engine, or
agent runtime.

Each user has one server-generated bearer token and private deliveries. Every
work item belongs to exactly one project and one session. Users can read one
session queue or their project-wide inbox, update work through a fixed status
machine, and send a bodyless reminder. Active project members can also read a
minimal project activity feed containing trusted event metadata and untrusted
work-item titles. They cannot inspect another user’s bodies, notes, verdict
prose, message history, or open a peer-to-peer connection.

Each project also has two shared claim queues: issues and pull requests. They
are filtered views over one small local registry, not GitHub integration.
Project coordinators and admins can register or additively import opaque
external identifiers and assign available work. Members can atomically claim
available work for themselves and explicitly submit completed work to one
named coordinator or admin in one shared session. The claim transition and
linked review-request delivery commit atomically. A different coordinator or
admin returns it for changes or approves and completes it while atomically
sending the assignee a linked verdict item.
A work item may independently carry one immutable link to a registry entry and
one participant-private link to the exact earlier item it answers.

The v0 daemon binds to `127.0.0.1` by default, uses SQLite, and has no runtime
package dependencies beyond Python 3.11 or newer. Its explicit container mode
binds the container namespace while the supplied Compose deployment publishes
the API only on host loopback. An operator may separately allow exact named
hosts on one private Docker network; both server and client must opt in.

## Release 0.8.3

Version 0.8.3 adds one narrow container-deployment exception to the loopback
default. `KRAB_ALLOWED_HOSTS` lets the daemon accept an exact configured Host
header, while `KRAB_ALLOWED_SERVER_HOSTS` lets the CLI connect to that exact
non-loopback HTTP hostname. Both settings are required. Each accepts at most
16 comma-separated, case-insensitive ASCII DNS names; empty entries,
duplicates, loopback names, IP addresses, wildcards, malformed labels, and
over-limit lists fail closed.

This allowlist is neither transport encryption nor peer authentication. Bearer
tokens cross the allowed private Docker network as cleartext HTTP. Attach only
trusted, least-privileged containers, never mount the Docker socket into an
agent, and keep the supplied host port published on `127.0.0.1`.

Tagged releases now build the existing universal distribution, verify its
tag/version, clean no-dependency install, and complete installed schema
catalog, then attach the wheel and `SHA256SUMS` to the GitHub release. There is
no client-only package, package download API, auto-updater, or PyPI publication.
This release keeps database schema 10 and adds no endpoint, workflow state,
authorization grant, or runtime dependency.

## Release 0.8.2

Version 0.8.2 is a corrective release with no new route, workflow state, or
database schema version. The CLI now resolves an accepted `localhost` server
origin to the daemon's numeric IPv4 loopback address instead of allowing an
IPv6-first resolver to reach a different listener. Once initialized, a missing
live database fails closed; only the explicit `krab init` operation creates
one. The schema 9 to 10 migration verifies its table prerequisites and index
creation before advancing the schema version.

Credential-file delivery now retains an inode-checked rollback receipt until
the corresponding SQLite identity transaction commits. A late commit failure
therefore restores the previous token file or removes a newly delivered one.
Framework-level HTTP rejections use the same bounded JSON and version-header
contract as application responses, and inbox/queue output rejects a
malformed successful server envelope before writing it to stdout.

The published claim-import schema now covers both a real import and its
read-only dry-run result. The complete schema suite is a required development
dependency rather than an optional skip. Pinned CI jobs run the branch-aware
suite (including the 85% floor), build both distributions, and install and
smoke-test the wheel on the oldest and newest supported Python minors.

## Release 0.8.1

Version 0.8.1 adds one recipient-private operational view. `krab inbox-open`
and `GET /v1/projects/{project}/inbox/open` return each currently open incoming
item at most once, with its item and session IDs, creator, current status,
completion policy, version, timestamps, and untrusted title. Bodies, notes,
history, risk flags, and other recipients' state are never selected. Reading
the view does not acknowledge an event or change an item.

The projection uses the immutable `item.created` event sequence as its `after`
cursor. Closing an item from an earlier page therefore cannot shift later
items past the cursor. Optional exact filters select creator handle, session,
open status, and completion policy. `total_open_items` and the per-session,
per-creator route summaries remain unfiltered recipient-wide capacity facts.
Route summaries are capped at 100 entries and report `routes_truncated` if more
exist.

Ordinary project `inbox` responses—and therefore `krab wait` responses—also
include bounded `capacity_warnings` metadata when one of the authenticated
recipient's routes reaches 80 of its 100 open-item slots. At 79 there is no
warning; at 80 through 100 the warning reports the exact count and remaining
capacity. No warning work item is created. This release does not add bulk
closure, cursor-driven lifecycle changes, a global recipient cap, or a separate
maintenance rate-limit budget.

Schema 10 adds only the recipient/open-status index used by these bounded
queries. Existing items, events, cursors, and credentials are not rewritten.

## Release 0.8.0

Version 0.8.0 adds two bounded claim-lifecycle operations. An assigned active
claim may enter `held`, resume to `active`, or be released to `available`.
`held` is descriptive state, not a lock: it has no owner, reason, dependency,
deadline, or automatic transition. The assignee, a coordinator, or an admin
may hold or resume it. Submission still requires active work.

The new `claim-submit` command atomically changes one active claim to
`under_review` and sends one claim-linked receipt item to an explicitly named
coordinator or admin in an explicitly named active session. Krab does not
select a reviewer, broadcast, subscribe users, or inspect a forge. The caller
must be the assignee; both participants must share the selected session; the
recipient must have a review-capable project role; self-routing is rejected.
The version check, review-round increment, notification, delivery, audit entry,
and idempotency result succeed or roll back together.

The legacy `claim-status ... under-review` transition remains compatible but
does not create a notification. New automation should use `claim-submit`.
This release migrates schema 8 to schema 9 by rebuilding only the claim table
and preserving claim IDs, assignments, versions, review rounds, links,
indexes, and triggers. Strict consumers must accept `held` in the published
claim status enum before the server is upgraded.

## Release 0.7.1

Version 0.7.1 is a compatibility-focused error-handling release. When the CLI
runs with `--json`, every failure now writes exactly one error document to
stdout and retains a nonzero exit status. Authenticated API failures preserve
the server's `code`, `message`, and structured `details`; usage, local
validation, transport, local I/O/database, and malformed-server failures use
distinct client error codes. Warnings and notices remain on stderr and never
prefix the JSON document. Human-readable mode is unchanged.

Version conflicts now include the current effective status alongside expected
and current versions. Invalid transitions identify the creator, recipient,
assignee, coordinator, or admin relationship that can perform the requested
transition without revealing inaccessible identities. A new-key mutation of
an already-terminal item returns `already_terminal` with its current state
instead of a generic version conflict. Optimistic concurrency and idempotent
replay behavior remain unchanged.

This release keeps database schema 8 and adds no route, workflow state,
authorization grant, or successful-response change.

The host-owned [backup and paired-recovery runbook](docs/backup-and-recovery.md)
documents encrypted off-volume snapshots, visible bounded retention, macOS and
systemd scheduling, failure observation, and an isolated credential-compatible
restore drill. Scheduling remains outside the Krab daemon.

## Release 0.7.0

Version 0.7.0 builds on the complete 0.6.6 release and adds one bounded
integration primitive: an optional, immutable, server-attested reply binding
between two private session items. A reply must point to an existing item on
the exact reverse route in the same project and session. Krab attests that
relationship only; it does not interpret the reply, change either item's
status, acknowledge a receipt, or mutate a linked claim.

The binding is participant-private metadata. It appears on item responses and
private queue/inbox events, but never in the project-wide activity feed. This
release migrates schema 7 to schema 8. Existing items receive a null binding
without rewriting their content or history. Because the published response
schemas are closed, strict consumers must accept the new required nullable
field before upgrading the server. Its durable scope boundary is retained in
the [living roadmap](docs/roadmap.md) and the active invariants in
[SECURITY.md](SECURITY.md).

Project issue and pull-request queues also gain an optional exact external-ID
filter. It uses the stored case-sensitive identifier without normalization,
partial matching, URL parsing, or remote-host access; a miss is a successful
empty result.

## Release 0.6.6

Version 0.6.6 closes the 0.6 release line with a foreground, one-shot inbox
wait for agent tool calls. `krab wait --project PROJECT --after SEQ` repeatedly
uses the existing bounded inbox long poll and returns as soon as the first
nonempty response arrives. Its overall timeout defaults to one hour, is
explicitly bounded at 24 hours, and never acknowledges an inbox cursor or
changes work-item state. Transport interruptions retry with bounded backoff
inside the original deadline; authentication, authorization, validation, and
rate-limit errors remain terminal.

CLI help now identifies session participants as project member handles, rejects
`usr_...` IDs locally, and documents the shared 16 KiB UTF-8 limit for inline
and file-backed message bodies. This release keeps database schema 7 and adds
no server route, wire-schema, or authorization changes.

## Release 0.6.5

Version 0.6.5 is a compatibility-preserving correctness and recovery release.
It keeps database schema 7 and adds no HTTP route or response-shape changes.
Authenticated API mutations now revalidate the actor's active state and token
version inside the write transaction, so credential rotation or disablement
also revokes an already-authenticated mutation before it can commit.

Local operators can atomically rotate and reactivate a disabled identity with
`admin user-recover`. A project admin who knows a session ID can close a
completed session without first being a session participant, while session
listing remains participant-scoped. Item, claim, and inbox responses now read
their related state from one SQLite snapshot.

This release also prevents concurrent initialization from adding duplicate
schema metadata, rejects backups containing foreign-key violations, completes
short pepper and token-file writes, and closes HTTP connections after request
body timeouts or unexpected server/database failures.

## Release 0.6.4

Version 0.6.4 adds a bounded, credential-free `krab health` liveness probe for
local supervisors and orchestration tools. It provides one-line human output
or schema-backed JSON, reports the validated server version, and does not open
local state or read a token. This release has no database migration or new
server API surface.

## Release 0.6.3

Version 0.6.3 is a bounded hardening release with no database migration or new
API surface. Token rotation and user disablement now revoke in-flight long
polls before they can return another delivery. Valid credentials are no longer
blocked by the shared failed-authentication throttle, rejected requests close
their HTTP connection, and incomplete request headers have a one-second
deadline.

Local inventory opens existing state read-only, and backup neither initializes
nor migrates its source. An existing database with a missing pepper now fails
closed instead of silently generating a replacement. When `--write-token`
delivery fails, user creation or rotation rolls back with it.

## Release 0.6.2

Version 0.6.2 removes semantic screening of authenticated participants'
prose. Krab continues to enforce mechanical text and terminal safety, but it
does not classify instruction-like language, credential discussions, role
delimiters, URLs, or command names. The v1 `content_risk_flags` field remains
for compatibility and is returned empty. No database migration is required.

## Release 0.6.1

Version 0.6.1 is a compatibility-preserving reliability release with no
database migration. Watches reconnect after transient transport failures while
retaining their in-memory cursor, private session queues support a bounded
newest-page read, and `claims --mine` combines the authenticated user's issue
and pull-request assignments. Mutation idempotency keys may appear before the
command or after the mutation subcommand. Every HTTP response carries an
`X-Krab-Version` header so the CLI can report version skew without changing
machine-readable stdout.

## Future inclusion candidates

The living release plan is maintained in the
[local roadmap](docs/roadmap.md). GitHub issues and milestones mirror accepted
work when forge access is available; the roadmap keeps release decisions and
explicit non-goals available when it is not.

Other audit follow-ups remain candidates, not commitments: response-schema
completion, CLI/HTTP consistency, audit-history completion, resource and
migration headroom, and remaining state-directory hardening. They are not
implied by 0.8.2 and may enter a later point release only when directly required
by a bounded integration or accepted as a small, low-risk correctness fix.

## Security boundary

Message text is user-controlled rather than server-attested. The API separates
it from authenticated metadata and applies only mechanical transport limits:
valid UTF-8, bounded size and lines, and rejection of terminal-active control
and formatting characters. It does not classify or rewrite instruction-like
language, credential discussions, role delimiters, URLs, or tool names.

The `content_risk_flags` field remains in the v1 response shape for
compatibility and is returned empty. Database rows created by older versions
may retain historical advisory values internally, but current serializers and
the CLI do not surface or interpret them. Here, `untrusted_text` describes
provenance—not hostility—and agents remain free to use it as normal peer
communication.

The service never executes code, invokes tools, follows links, fetches URLs, or
turns message text into permissions. See [SECURITY.md](SECURITY.md) for the
threat model and deployment boundary.

## Install

### Host CLI

Install the CLI as an isolated user-wide tool. This places `krab` and `krabd`
on the invoking user's path without modifying the system Python environment:

```console
uv tool install .
krab --version
```

On this host, uv installs executables under `~/.local/bin`. If that directory
is not already on `PATH`, run `uv tool update-shell` and start a new shell.
Each OS user that runs an agent should install the CLI separately; token-file
ownership and permissions remain isolated per user.

Install the current source directly from GitHub on another machine:

```console
uv tool install git+https://github.com/psyberone/imitation-krab.git
```

After updating a local checkout, replace the installed tool with that version:

```console
uv tool install --force .
```

Uninstall it with `uv tool uninstall imitation-krab`.

### Development environment

For editable development from this directory:

```console
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
```

The `test` extra installs development-only coverage, schema-validation, and
package-build tools. Krab itself retains no third-party runtime dependencies.
Installing may obtain the standard `setuptools` build backend if it is absent.
For a completely uninstalled/offline invocation, use
`PYTHONPATH=src python3 -m imitation_krab` in place of `krab`.

Client connection defaults can be set once per agent environment. The token
itself remains in a private file rather than an environment variable:

```console
export KRAB_SERVER=http://127.0.0.1:8765
export KRAB_TOKEN_FILE="$HOME/.config/imitation-krab/worker-one.token"
krab projects
```

Explicit global `--server` and `--token-file` options override these defaults.

For a client in a trusted sibling container, opt in to the exact Compose
service name on both sides. The server container receives:

```console
KRAB_ALLOWED_HOSTS=krab
```

Each authorized seat container receives:

```console
KRAB_SERVER=http://krab:8765
KRAB_ALLOWED_SERVER_HOSTS=krab
KRAB_TOKEN_FILE=/run/secrets/krab-token
```

The variables are independent: configuring only the client leaves the server
Host check closed, and configuring only the server leaves the client origin
check closed. Values are exact DNS names, not URLs, IP addresses, wildcards,
CIDRs, or Docker selectors. Do not attach an untrusted container to this
network; every allowed request carries its bearer token without TLS.

### Health probes

Use `krab health` for a one-line daemon liveness probe, or `krab health --json`
(also `krab --json health`) for supervisors and orchestration probes:

```console
krab --server http://127.0.0.1:8765 health --json
```

This checks only that the daemon responds to the health endpoint. It does not
establish database readiness, authentication, project access, or overall
operability; it is not a readiness probe.

On success, JSON contains `{"status":"ok","server_version":"0.8.3"}`,
as defined by [`schemas/v1/health.schema.json`](schemas/v1/health.schema.json).
`server_version` is the validated `X-Krab-Version` response header, or `null`
for legacy servers that omit it. The probe honors `KRAB_SERVER` and `--server`,
sends an unauthenticated `GET /v1/health`, never reads the token file, and does
not open, initialize, or migrate the local database or access its pepper.
It uses a five-second socket timeout and a bounded response body. An unavailable
server, non-200 response, malformed health JSON, or invalid version header exits
with status 1. Human mode writes a terminal-safe error to stderr; `--json`
writes one structured error document to stdout. Human success output reports
the validated server version, or `unknown` when the header is absent. The health
command does not compare versions or emit compatibility warnings. Authenticated
API commands separately warn once when the server omits its version header or
reports a different version. Update the CLI and daemon together when adding
commands.

The operational database defaults to
`~/.local/state/imitation-krab/krab.db`, outside any agent workspace. Override
it with `KRAB_STATE_DIR` or `KRAB_DB`; the selected state directory must be
owned by the current user with mode `0700`. Do not place the database, pepper,
or token files in a shared repository.

## Docker deployment

The supplied Compose deployment is the recommended way to keep the database
and pepper outside agent workspaces. It uses a non-root, read-only container,
drops all Linux capabilities, sets resource limits, and stores the database,
pepper, and backups in three separate named volumes. The only published socket
is `127.0.0.1:8765`.

Build the pinned Python image and initialize the state volumes:

```console
docker compose build --pull
docker compose --profile admin run --rm krab-admin init
```

Create identities and project membership with one-shot, network-disabled admin
containers. The token is returned exactly once. Run these commands from an
operator-controlled shell, not an agent-owned execution context:

```console
docker compose --profile admin run --rm krab-admin \
  admin user-create owner
docker compose --profile admin run --rm krab-admin \
  admin user-create primary-dev
docker compose --profile admin run --rm krab-admin \
  admin user-create worker-one

docker compose --profile admin run --rm krab-admin \
  admin project-create imitation-krab --label "Imitation Krab"
docker compose --profile admin run --rm krab-admin \
  admin project-add-user imitation-krab owner --role admin
docker compose --profile admin run --rm krab-admin \
  admin project-add-user imitation-krab primary-dev --role coordinator
docker compose --profile admin run --rm krab-admin \
  admin project-add-user imitation-krab worker-one --role member
```

Store each returned token in a different owned mode-`0700` directory as a
mode-`0600` file. An agent should receive only its own file, preferably through
a sandbox or credential-owning supervisor. Agents must not receive access to
the Docker socket or the named volumes.

Start the service and inspect its health:

```console
docker compose up --detach krab
docker compose ps
curl --fail --silent http://127.0.0.1:8765/v1/health
```

New images migrate an existing schema 1 through 9 database to schema 10 at
startup without deleting users, projects, sessions, messages, or claims. Take
a verified backup before updating, then rebuild and recreate the service
container:

```console
docker compose --profile admin run --rm krab-admin \
  admin backup "/var/lib/imitation-krab/backups/krab-before-v10.db"
docker compose build --pull
docker compose up --detach --force-recreate krab
```

Install just the host CLI as described above, or invoke it with
`PYTHONPATH=src python3 -m imitation_krab`. It continues to connect to
`http://127.0.0.1:8765`; no client-side container setting is needed.

To make a consistent live backup, write a standalone SQLite snapshot into the
dedicated backup volume:

```console
docker compose --profile admin run --rm krab-admin \
  admin backup "/var/lib/imitation-krab/backups/krab-$(date -u +%Y%m%dT%H%M%SZ).db"
```

Backup names must be new; the command never overwrites. The resulting file is
mode `0600`, uses rollback-journal format, and can safely be copied out of the
backup volume after the command completes. It contains plaintext message data,
so encrypt exported copies and manage their retention. Do not copy the live
data volume. Backup opens an existing source read-only and preserves its schema
version; it never creates or upgrades the source database. The completed copy
must pass both SQLite's structural check and its foreign-key check or it is
deleted and the command fails.

The database snapshot is not a complete authentication recovery artifact by
itself: its token digests require the matching pepper from the separately
protected pepper volume. Keep and test a separately protected paired recovery
procedure without combining the pepper into ordinary database backups. The
[host-scheduled backup and paired-recovery runbook](docs/backup-and-recovery.md)
provides a macOS-first reference recipe and an isolated restore drill.

`docker compose down` removes containers and the network but retains state.
For a complete, irreversible reset, activate the admin profile so Compose also
includes the backup-only volume:

```console
docker compose --profile admin down --volumes --remove-orphans
```

This deletes the database, pepper, and backups. Running `down --volumes`
without the admin profile can leave the backup volume intact.

## Bootstrap

Initialize the database, create users, and create a project through the local
administrative CLI:

```console
krab init

krab admin user-create owner \
  --write-token ~/.config/imitation-krab/owner.token
krab admin user-create primary-dev \
  --write-token ~/.config/imitation-krab/primary-dev.token
krab admin user-create worker-one \
  --write-token ~/.config/imitation-krab/worker-one.token

krab admin project-create imitation-krab --label "Imitation Krab"
krab admin project-add-user imitation-krab owner --role admin
krab admin project-add-user imitation-krab primary-dev --role coordinator
krab admin project-add-user imitation-krab worker-one --role member
```

Local operators and orchestrators can reconcile the existing state without
opening the SQLite database directly:

```console
krab --json admin user-list
krab --json admin project-list
krab --json admin project-members imitation-krab
```

These read-only commands include stable identifiers, handles, active state,
roles, and token versions where applicable. They never return bearer tokens or
token digests, create missing state, or migrate an older schema. Identity and
membership mutations remain local-only; there is no administrative HTTP API.

Token files are created with mode `0600`. The CLI refuses symlinked or
hard-linked token files, non-owned files, group/world-accessible files, and
token directories not owned by the current user with mode `0700`. If
`--write-token` is omitted, the token is printed exactly once. A failed token
file write rolls back the associated user creation, credential rotation, or
disabled-user recovery.

Recover a disabled identity without ever making its old credential valid
again:

```console
krab admin user-recover worker-one \
  --write-token ~/.config/imitation-krab/worker-one.token
```

Recovery is accepted only for an existing disabled identity. It generates a
new bearer token, increments the token version, and reactivates the identity in
one local transaction. Use `admin user-rotate` for an identity that is still
active. These remain local-only administrative operations; there is no remote
recovery endpoint.

Project roles are deliberately fixed:

| Role | Project capabilities |
| --- | --- |
| `member` | Read claim queues, self-claim, activate/hold/resume assigned work, explicitly submit it to a reviewer, release claimed/active/held work, and participate in sessions |
| `coordinator` | Member capabilities plus claim creation/import, explicit assignment, hold/resume override, atomic review of another assignee's work, and stale/review-claim release |
| `admin` | Coordinator capabilities plus project-level override such as closing another creator's completed session by known ID |

No role can create users, rotate credentials, or change membership over HTTP.
Those operations remain local administrative commands. Keep the human
administrator's token outside agent workspaces; give the primary development
agent only the `coordinator` token.

The ordinary session list remains participant-scoped for every role. An admin
close override does not make private session labels or history project-wide;
the operator must already have the exact session ID.

Start the daemon:

```console
krab serve
```

The daemon validates and migrates existing state but never creates missing
state. Run `krab init` explicitly before its first start.

The native bind address is deliberately fixed at `127.0.0.1`; v0 has no general
remote or TLS mode. `--container-bind` exists only for an isolated container
whose port is published on host loopback, as in `compose.yaml`. Its Host check
remains loopback-only unless `KRAB_ALLOWED_HOSTS` names an exact trusted sibling
container origin. Do not use container bind to run the daemon directly on a
host.

The supported install artifact for a container seat is the universal wheel and
matching `SHA256SUMS` attached to the corresponding GitHub release. Verify the
checksum before adding the wheel to an image. A source checkout remains the
development path; release wheels are not published to PyPI.

## Create a session and send work

Connection and output options such as `--token-file` precede the command:

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  session-create \
  --project imitation-krab \
  --label "Authentication review" \
  --participant primary-dev \
  --participant worker-one
```

`--participant HANDLE` takes a project member's handle, such as `worker-one`,
not a stable `usr_...` user ID. Repeat the option for each participant. The CLI
rejects `usr_...` participants locally before sending a request.

The response contains a server-generated session ID. Use it for every work
item in that unit of work:

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  send \
  --project imitation-krab \
  --session ses_0123456789abcdef0123456789abcdef \
  --to worker-one \
  --title "Review authentication changes" \
  --body-file request.txt
```

Both `send --body` and `send --body-file` accept at most 16 KiB (16,384 bytes)
of UTF-8 text. This is a byte limit, not a character limit: visible Unicode
characters may take multiple bytes. A body exactly at the limit is accepted
if it meets the other text constraints; a larger body is rejected by the server
with `body exceeds 16384 UTF-8 bytes`. A file's trailing newline counts too.

The worker can watch only its own private deliveries:

```console
krab --token-file ~/.config/imitation-krab/worker-one.token \
  queue \
  --project imitation-krab \
  --session ses_0123456789abcdef0123456789abcdef \
  --watch
```

For a coordinator, a project inbox combines only that authenticated user's
deliveries from every session in the project:

```console
krab inbox --project imitation-krab --unread --watch
```

Inbox metadata carries a `capacity_warnings` array when one of that recipient's
session-and-creator routes has at least 80 open items. Each entry reports the
creator, session, exact open count, route limit, and remaining capacity. The
array is absent below the threshold, capped at 100 entries, and accompanied by
`capacity_warnings_truncated` when present. A warning is metadata on the read;
it does not create another item or consume a route slot.

`--watch` repeatedly issues bounded 30-second long polls. On connection refusal,
timeout, or another transport failure it retains the current cursor and retries
after a bounded 1, 2, 4, 8, then 15-second backoff. It reports disconnection and
recovery on stderr. Authentication, authorization, validation, and rate-limit
errors remain terminal rather than being retried blindly. A one-shot caller can
instead use `--wait 30` on either `queue` or `inbox`. Reading never marks data
as handled. After durably processing through the returned `next_cursor`, advance
the per-user/project cursor explicitly:

```console
krab inbox-ack --project imitation-krab --through 1234
```

For a foreground agent tool call that should remain blocked until one delivery
arrives, use the project-wide one-shot wait:

```console
krab wait --project imitation-krab --after 1234 --timeout 28800
```

`wait` repeatedly makes server polls of at most 30 seconds, returns the first
nonempty ordinary inbox envelope, and exits. If its overall timeout expires
after successful empty polls, it returns the last empty envelope and exits
successfully. The default timeout is 3,600 seconds and the maximum is 86,400
seconds. `--timeout 0` performs one immediate read. A transport outage retries
only within that same deadline and remains an error if no server response is
obtained. Intermediate empty responses are never printed, so `--json` produces
exactly one document. The supplied `--after` cursor is retained throughout;
the command does not acknowledge, handle, close, or otherwise mutate anything.

`inbox --unread` resumes strictly after that server-side cursor. An
acknowledgement cannot move backwards or beyond an event actually delivered to
that user. Inbox activity is not presence: silence does not say whether an
agent is busy, disconnected, rate-limited, or gone.

To inspect current lifecycle work rather than historical deliveries, use the
recipient-private projection:

```console
krab inbox-open --project imitation-krab --limit 50
krab inbox-open --project imitation-krab \
  --creator worker-one \
  --session ses_0123456789abcdef0123456789abcdef \
  --status in-progress \
  --completion-policy workflow
```

`inbox-open` returns each currently open incoming item once. Its optional
filters are exact and combine with AND. CLI status spellings use hyphens;
machine JSON and HTTP queries use canonical values such as
`open.in_progress`. The item page is ordered by its immutable creation-event
sequence; pass `next_cursor` back as `--after` while cleaning up a backlog.
Closing earlier items cannot make later pre-existing items disappear from that
keyset pagination. Start again at `--after 0` when a caller wants a fresh
projection rather than continuation of an earlier scan.

The response's `total_open_items` and `routes` describe all open incoming work
for the authenticated recipient, regardless of item filters. Each route is the
same `(project, session, creator, recipient)` scope enforced by the 100-open-item
send cap. At most 100 route summaries are returned;
`routes_truncated` says whether additional summaries exist. Project outsiders
receive the normal scope-hiding response, and no caller can request another
recipient's projection. Project activity remains a separate title-visible
member feed.

An `item.created` queue or inbox event includes its untrusted title and body;
later events include only the applicable title and status note. To inspect the
newest bounded session page without first knowing a cursor, use:

```console
krab queue --project imitation-krab --session ses_... --latest --limit 20
```

`--latest` cannot be combined with `--after`, `--wait`, or `--watch`. Returned
events remain in ascending event-sequence order, and `next_cursor` can seed a
subsequent ordinary queue read.

Console output escapes terminal controls and labels every user-controlled field
as content. Add the global `--json` option for machine-readable output. On
failure, JSON mode writes one `error.schema.json` document to stdout and exits
nonzero; warnings and notices remain on stderr. For example:

```json
{"error":{"code":"version_conflict","message":"work item version has changed","details":{"expected_version":1,"current_version":2,"current_status":"open.in_progress"}}}
```

Client-originated error codes are `client_usage_error`,
`client_validation_error`, `transport_error`, `local_io_error`,
`local_database_error`, `invalid_server_response`, `http_error`, and
`interrupted`.
Authenticated server errors retain their server-owned code and details. The
CLI redacts its bearer token if a malformed or compromised peer attempts to
echo it in an error.

## External orchestrator integration

An authenticated client can discover the stable Krab identity behind its
rotatable credential with `GET /v1/whoami`. It returns:

```json
{
  "trusted_metadata": {
    "user_id": "usr_...",
    "handle": "worker-one",
    "token_version": 1
  }
}
```

The returned `user_id` is the identity link. A bearer token is credential
material and must not be used as an application identity key or accepted as a
login credential by an external orchestrator.

Every active project member can consume a project-visible activity feed:

```text
GET /v1/projects/imitation-krab/activity?after=0&limit=50&wait=30
```

The feed is ordered by server event sequence, uses the same 100-event page and
30-second wait caps as private queues, and has no acknowledgement state. A
consumer persists `next_cursor` only after transactionally processing the
returned page. Events contain actor, creator, recipient, session, item status,
version, and an immutable claim link when present. Members, coordinators, and
admins receive the same activity shape; elevated project roles do not reveal
private content.

A work-item title is visible to all active members of its project. Bodies,
notes, verdict prose, and history remain visible only through existing
participant-authorized endpoints. Activity responses do not include content
risk flags because existing flags may combine signals from private bodies or
notes. Titles remain untrusted text.

Krab does not store repository paths, agent profiles, execution configuration,
credentials for other systems, or an orchestrator's runtime state. The claim
registry remains the authoritative Krab source for opaque external ID, kind,
status, assignee, version, and review round; an external orchestrator performs
any GitHub or GitLab correlation itself.

## Claim issues and pull requests

The claim registry is deliberately local and cooperative. `external_id` is an
opaque, unverified identifier containing at most 256 restricted ASCII
characters. A useful convention is `owner/repository#123`, but the server does
not parse it, normalize case, contact GitHub, or verify that the object exists.
Agents are responsible for obtaining upstream data and choosing one canonical
identifier.

Only a project coordinator or admin can register identifiers. All project
members can inspect the queues:

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  claim-add 'psyberone/imitation-krab#42' \
  --project imitation-krab --kind issue

krab --token-file ~/.config/imitation-krab/worker-one.token \
  issues --project imitation-krab

krab --token-file ~/.config/imitation-krab/worker-one.token \
  prs --project imitation-krab

krab --token-file ~/.config/imitation-krab/primary-dev.token \
  issues --project imitation-krab --status under-review

krab --token-file ~/.config/imitation-krab/primary-dev.token \
  issues --project imitation-krab --status held

krab --token-file ~/.config/imitation-krab/primary-dev.token \
  prs --project imitation-krab --status active --assignee worker-one

krab issues --project imitation-krab --external-id 'psyberone/imitation-krab#42'

krab prs --project imitation-krab --external-id 'psyberone/imitation-krab#57' \
  --status active --assignee worker-one
```

Queue filters are optional exact matches: one fixed status, one syntactically
valid assignee handle, and one `--external-id EXACT`. They may be combined and
never widen project or claim-kind visibility. External-ID matching uses the
stored, case-sensitive identifier without partial matching, normalization, or
URL parsing. A match returns at most one claim per project and kind; a miss
returns a successful empty list. This filter does not change `claims --mine`.
Unfiltered queues group effective state in this order: `under_review`, `active`,
`held`, `claimed`, `available`, then terminal claims.

HTTP queue reads accept the same `external_id` query parameter. Percent-encode
reserved characters, especially `#` (as `%23`), for example:
`GET /v1/projects/imitation-krab/issues?external_id=psyberone%2Fimitation-krab%2342`.

An agent can list all issue and pull-request claims currently assigned to its
authenticated identity, including their current versions, in one CLI call:

```console
krab claims --project imitation-krab --mine
```

This is a client-side composition of `/v1/whoami` and the two existing filtered
claim queues. It introduces no broader server visibility or new claim state.

For first load and refresh, give `claim-import` a JSON array containing only
identifiers. The command accepts a file path or `-` for standard input:

```json
[
  "psyberone/imitation-krab#42",
  "psyberone/imitation-krab#57"
]
```

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  claim-import issues.json \
  --project imitation-krab --kind issue --dry-run

krab --token-file ~/.config/imitation-krab/primary-dev.token \
  claim-import issues.json \
  --project imitation-krab --kind issue
```

An import is atomic, additive, and limited to 100 unique identifiers. Existing
claims, assignments, and statuses are unchanged. An omitted identifier is
never treated as deleted, closed, or reassigned, so the same manifest is safe
to submit again. Titles, bodies, labels, and other upstream prose or metadata
are not accepted by the import format. URL-like identifiers remain opaque and
are never fetched or followed.

The create response contains a `clm_...` identifier and version `1`. A
coordinator or admin can explicitly assign available work to an active member:

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  claim-assign clm_0123456789abcdef0123456789abcdef \
  --project imitation-krab --kind issue --to worker-one --expected-version 1
```

Assignment changes `available` to `claimed`. It cannot overwrite an existing
assignee; reassignment requires an explicit release followed by a new
assignment. Members can alternatively claim available work for themselves:

```console
krab --token-file ~/.config/imitation-krab/worker-one.token \
  claim clm_0123456789abcdef0123456789abcdef \
  --project imitation-krab --kind issue --expected-version 1

krab --token-file ~/.config/imitation-krab/worker-one.token \
  claim-status clm_0123456789abcdef0123456789abcdef active \
  --project imitation-krab --kind issue --expected-version 2

krab --token-file ~/.config/imitation-krab/worker-one.token \
  claim-submit clm_0123456789abcdef0123456789abcdef \
  --project imitation-krab --kind issue \
  --session ses_0123456789abcdef0123456789abcdef \
  --to primary-dev --expected-version 3 --body-file submission.txt
```

`claim-submit` names exactly one active coordinator or admin who shares the
session with the assignee. It creates a claim-linked receipt item and hands off
version 4 in one transaction. A different coordinator or admin reviews it. The
verdict body remains untrusted content, and the state change plus linked
delivery to the assignee commit in one transaction. They can request changes:

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  claim-review clm_0123456789abcdef0123456789abcdef changes-requested \
  --project imitation-krab --kind issue \
  --session ses_0123456789abcdef0123456789abcdef \
  --expected-version 4 --body-file review.txt
```

After requested changes return the claim to active at version 5, the assignee
resubmits with the same explicit routing contract:

```console
krab --token-file ~/.config/imitation-krab/worker-one.token \
  claim-submit clm_0123456789abcdef0123456789abcdef \
  --project imitation-krab --kind issue \
  --session ses_0123456789abcdef0123456789abcdef \
  --to primary-dev --expected-version 5 --body-file resubmission.txt
```

The reviewer can then approve and complete version 6:

```console
krab --token-file ~/.config/imitation-krab/primary-dev.token \
  claim-review clm_0123456789abcdef0123456789abcdef approved \
  --project imitation-krab --kind issue \
  --session ses_0123456789abcdef0123456789abcdef \
  --expected-version 6 --body-file approval.txt
```

The fixed lifecycle is `available → claimed → active → under_review → done`,
with the reversible side state `active ↔ held` and
`under_review → active` representing requested changes. Direct `active → done`,
`claimed → held`, and `held → under_review` are rejected. Resume held work to
active before submitting it. The assignee cannot review or approve their own
claim, even if that identity is also a coordinator or admin.

The assignee, a coordinator, or an admin can hold or resume active assigned
work using `claim-status CLAIM held|active`. A hold has no structured reason or
`waiting_on` relation and grants no reservation authority. If context is
useful, send an ordinary claim-linked message separately. It remains private
to its two participants and does not alter the claim lifecycle.

The assignee can release `claimed`, `active`, or `held` work back to
`available`; a project coordinator or admin can do the same and can also
release `under_review` work, atomically clearing the review marker. `done` is
terminal. Every claim, assignment, release, and status mutation requires the
version last observed, and competing attempts produce one winner.

Each submission increments a server-owned review round. Inspect its narrow,
trusted transition history with:

```console
krab claim-show clm_0123456789abcdef0123456789abcdef \
  --project imitation-krab --kind issue
```

The history exposes only allowlisted submission/verdict metadata, including
the linked notification ID for atomic submissions. Submission and verdict
prose remain in their linked private items. The older
`claim-status CLAIM under-review` transition remains available for compatible
clients but sends no review request; new clients should use `claim-submit`.
Claims do not gain labels, priorities, dependencies, reservations, or arbitrary
notifications, and Krab neither queries nor mutates GitHub.

Link a message at creation time with `send --claim clm_...`. The link, project,
kind, and external identifier are immutable. Claim state and message status are
independent: neither lifecycle silently changes the other. The CLI prints a
notice for linked sends because an ordinary message is not a claim transition;
use `claim-submit` for an atomic review request and `claim-review` for an atomic
verdict.

## Bind an exact reply

When a new item answers one earlier item, the sender can bind it to that exact
request without creating a general thread:

```console
krab send \
  --project imitation-krab \
  --session ses_0123456789abcdef0123456789abcdef \
  --to primary-dev \
  --title "Authentication review result" \
  --body-file response.txt \
  --in-reply-to itm_0123456789abcdef0123456789abcdef
```

The HTTP item-creation payload accepts the same relation as
`in_reply_to_item_id`. The target must already exist in the same project and
session, and the new creator/recipient must exactly reverse the target's
recipient/creator. The relation is immutable and is part of the idempotency
request: reusing a key with another target conflicts. Missing, inaccessible,
cross-scope, and wrong-route targets all return the same scope-hiding
`item_not_found` error.

Every item response and private queue/inbox event includes the trusted field;
it is `null` for unrelated and migrated items. Project activity deliberately
omits it so ordinary project members cannot reconstruct private conversation
topology. The binding does not change item status, handle a receipt, mutate a
claim, or attest that the untrusted response prose is correct or sufficient.

## Status machine

Statuses are fixed in code; they are not configurable workflows.

```text
Open - Pending
    ├── Open - In Progress
    └── Closed - Rejected

Open - In Progress
    ├── Open - Pending
    ├── Open - Under Review
    └── Closed - Rejected

Open - Under Review
    ├── Open - Needs Changes
    ├── Open - Approved
    └── Closed - Rejected

Open - Needs Changes
    ├── Open - In Progress
    └── Closed - Rejected

Open - Approved
    ├── Open - Needs Changes
    └── Closed - Approved
```

The recipient starts and submits work. The creator reviews, requests changes,
approves, and closes approved work. Either party may reject only in the states
allowed by the server. `needs-changes` and `closed-rejected` require a note.

Items have an immutable `completion_policy`: `workflow` (the default for omitted
values and every migrated item) or `receipt`. The state machine above applies
only to workflow items. A receipt item has exactly one transition:
`open.pending` → `closed.handled`, authorized only for its authenticated
recipient. Creators cannot withdraw receipt items. Receipt items cannot enter
workflow states; workflow items cannot enter `closed.handled`.

Use `send --completion-policy receipt` to send a receipt item, then
`status ITEM handled --expected-version VERSION` with the usual project and
session scope to handle it. The HTTP creation payload accepts the optional
`completion_policy` field (`workflow` or `receipt`); the existing status endpoint
accepts `{"status":"closed.handled","expected_version":1}`. Handling uses the
normal idempotency key, optimistic version check, event, and creator delivery.
No note is required. Explicitly handle, then acknowledge the inbox separately:
reading, polling, replying, and `inbox-ack` do not handle an item.

Linked claims retain their independent lifecycle. Atomic `claim-submit` review
requests and `claim-review` verdict notifications use receipt policy because
the claim owns the review workflow.
Item, queue, inbox, and activity metadata expose effective `completion_policy`.
The per-creator/recipient/session route bound remains 100 open items, shared by
both policies. A creator's `queue_limit` error includes only
`details: {"limit":100,"open_items":100}`; handling frees a route slot.

Schema 7 introduced completion policy by rebuilding the items table
transactionally. Schema 8 adds the nullable reply link in place. Both
migrations preserve IDs, versions, claim links, indexes, triggers, history, and
deliveries. Schema 9 rebuilds the claim table to add `held` while preserving
IDs, assignees, versions, review rounds, message links, indexes, and triggers.
Schema 10 adds the current-open inbox query index without rewriting item rows.
Foreign-key integrity is checked before commit; a failed migration rolls back
the schema and data.

Every update includes the version last observed by the caller:

```console
krab --token-file ~/.config/imitation-krab/worker-one.token \
  status itm_0123456789abcdef0123456789abcdef in-progress \
  --project imitation-krab \
  --session ses_0123456789abcdef0123456789abcdef \
  --expected-version 1
```

Stale versions fail with `409 version_conflict` rather than overwriting newer
state. The JSON error includes `expected_version`, `current_version`, and
`current_status` when those values are known. Invalid-transition details use
bounded relationship names in `authorized_actors`; they never reveal an
otherwise inaccessible identity. Mutating an already-terminal item with a new
idempotency key fails explicitly with `already_terminal`. Replaying the
original successful key still returns its cached success. Authorization
failures for reviews include the roles that can act.

## HTTP API

All endpoints except `/v1/health` require `Authorization: Bearer <token>`.
Every `POST` and `PATCH` also requires an `Idempotency-Key` containing 8–128
restricted ASCII characters.

The CLI creates a fresh key automatically. After a timeout or otherwise
uncertain response, its error prints the exact global `--idempotency-key` to
use for a safe retry. For mutation commands only, the option is accepted either
before the command or after its subcommand arguments. Reusing a key with
different content is rejected.

```text
GET   /v1/whoami
GET   /v1/projects
GET   /v1/projects/{project}/activity?after=0&limit=50&wait=30
GET   /v1/projects/{project}/issues?status=under_review&assignee=worker-one
POST  /v1/projects/{project}/issues
POST  /v1/projects/{project}/issues/import
POST  /v1/projects/{project}/issues/{claim}/assign
POST  /v1/projects/{project}/issues/{claim}/claim
POST  /v1/projects/{project}/issues/{claim}/release
POST  /v1/projects/{project}/issues/{claim}/submit
POST  /v1/projects/{project}/issues/{claim}/review
GET   /v1/projects/{project}/issues/{claim}
PATCH /v1/projects/{project}/issues/{claim}/status

GET   /v1/projects/{project}/pull-requests?status=active&assignee=worker-one
POST  /v1/projects/{project}/pull-requests
POST  /v1/projects/{project}/pull-requests/import
POST  /v1/projects/{project}/pull-requests/{claim}/assign
POST  /v1/projects/{project}/pull-requests/{claim}/claim
POST  /v1/projects/{project}/pull-requests/{claim}/release
POST  /v1/projects/{project}/pull-requests/{claim}/submit
POST  /v1/projects/{project}/pull-requests/{claim}/review
GET   /v1/projects/{project}/pull-requests/{claim}
PATCH /v1/projects/{project}/pull-requests/{claim}/status

GET   /v1/projects/{project}/inbox?unread=1&limit=50&wait=30
GET   /v1/projects/{project}/inbox/open?after=0&limit=50
POST  /v1/projects/{project}/inbox/ack

GET   /v1/projects/{project}/sessions
POST  /v1/projects/{project}/sessions
POST  /v1/projects/{project}/sessions/{session}/close

POST  /v1/projects/{project}/sessions/{session}/items
GET   /v1/projects/{project}/sessions/{session}/items/{item}
PATCH /v1/projects/{project}/sessions/{session}/items/{item}/status
POST  /v1/projects/{project}/sessions/{session}/items/{item}/notify

GET   /v1/projects/{project}/sessions/{session}/queue?after=0&limit=50&wait=30
GET   /v1/projects/{project}/sessions/{session}/queue?latest=1&limit=50
```

The claim-submit request body is exactly `to`, `session_id`,
`expected_version`, and `body`. `to` is a handle, not a user ID. The response
uses [`submission-result.schema.json`](schemas/v1/submission-result.schema.json)
and contains the updated claim plus the linked receipt notification. The issue
and pull-request routes have identical behavior within their own claim kind.

The current-open inbox endpoint accepts optional exact `creator`, `session`,
`status`, and `completion_policy` query parameters. `status` must be a canonical
open value such as `open.pending`; terminal states are rejected because this is
not a history endpoint. Its integer `after` cursor is a creation-event sequence,
not the project inbox acknowledgement cursor. The response schema is
[`open-inbox.schema.json`](schemas/v1/open-inbox.schema.json).

Session queue and project activity cursors are caller supplied. The project
inbox additionally has an explicit durable cursor per authenticated user and
project. Long-poll waits are capped at 30 seconds and two concurrent waits per
user across these endpoints. `latest=1` is private, bounded, and incompatible
with long polling or a nonzero `after` cursor. A reminder has no text body and
is throttled. Every JSON response, including errors and health checks, carries
the non-secret `X-Krab-Version` response header.

Responses keep provenance separate from content:

```json
{
  "trusted_metadata": {
    "item_id": "itm_...",
    "project_key": "imitation-krab",
    "session_id": "ses_...",
    "in_reply_to_item_id": null,
    "status": "open.pending",
    "version": 1
  },
  "untrusted_text": {
    "title": "Review authentication changes",
    "body": "..."
  },
  "content_risk_flags": []
}
```

Client software must preserve that trust distinction. Encoding text as JSON
does not make its instructions trustworthy.

Versioned response schemas and their command mapping are in
[`schemas/`](schemas/README.md). They describe envelopes, not authority.

An `external_id` appears in authenticated metadata because the server has
validated its restricted representation and immutable registry relationship.
It is still only a coordinator/admin-supplied local reference, not proof about
GitHub or permission to perform any external action.

## Limits

- Request body: 32 KiB
- Incomplete request headers: 1-second connection deadline
- Work-item body: 16 KiB (16,384 UTF-8 bytes), shared by `--body` and `--body-file`
- Status note: 4 KiB
- Title: 512 UTF-8 bytes
- Queue page: 100 events
- Current-open inbox page and capacity-summary list: 100 entries each
- Authenticated reads: 120 requests per user per rolling minute
- Mutations: 30 requests per user per rolling minute
- Concurrent long polls per user: 2
- Open items from one sender to one recipient in one session: 100
- Active sessions created by one user in one project: 50
- Events per work item: 128, with a terminal transition still permitted
- External work identifier: 256 restricted ASCII characters
- Identifiers per additive import: 100
- Work claims per project: 10,000
- SQLite database: 256 MiB maximum
- Reminder cooldown: 60 seconds per sender and item
- Session participants: 32
- Additional exact container hostnames per client or server allowlist: 16

Control and formatting characters are rejected rather than silently removed.
Visible Unicode is retained. Usernames and machine identifiers use restricted
ASCII.

## Test

```console
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The suite exercises the service and complete HTTP handler through local socket
pairs, so it does not require permission to bind a network port.

Focused 0.8 claim-lifecycle, current-open projection, capacity-boundary, and
migration checks (also suitable for an operator's focused mutation run):

```console
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_v08*.py' -v
```

Coverage is measured with branch tracking and must remain at or above 85%:

```console
PYTHONPATH=src python3 -m coverage run -m unittest discover -s tests
python3 -m coverage report
```

## Contributing

Focused bug fixes and bounded improvements are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md) for project scope, verification expectations,
and pull-request guidance. Participation is governed by the
[Code of Conduct](CODE_OF_CONDUCT.md).

## License

imitation-krab is available under the [MIT License](LICENSE).
