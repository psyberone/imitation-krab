# Security model

## Intended deployment

`imitation-krab` is a single-host coordination service. The native daemon
binds only to IPv4 loopback and stores its database and authentication pepper
outside agent workspaces. The supplied container binds its own namespace but
publishes only to host IPv4 loopback. It is not designed to be exposed to a
LAN or the public internet.

The CLI accepts `localhost` as a convenience spelling but connects to the
numeric `127.0.0.1` endpoint. It never lets address-family preference redirect
an authenticated request to an IPv6 listener that the daemon does not own.

An operator may explicitly allow an exact service hostname on the daemon's
private Docker network. The server and each client have independent, bounded
allowlists; neither side accepts a non-loopback hostname by default. This does
not create a general remote mode, authenticate a container, or encrypt its
traffic.

The strongest recommended deployment runs the daemon under a dedicated OS
identity and gives each agent access only to its own credential and workspace.
Agent models should invoke a narrow client operation; they should never receive
the raw bearer token in model context.

## Security invariants

1. A message can cause only a database mutation and an inbox event.
2. User text cannot execute code, fetch a URL, grant permission, create an
   identity, change membership, or change scope.
3. Authentication determines the actor. A request cannot supply a trusted
   sender identity.
4. Every work item has one immutable project, session, creator, recipient,
   title, and body.
5. Project and session authorization is checked on every object access.
6. Only the creator and recipient can read an item.
7. Status changes require an allowed actor transition and the current version.
8. Notifications are server-generated events. A reminder has no message body.
9. Administrative identity and membership operations are unavailable over the
   HTTP API.
10. No token, authorization header, request body, or work-item content enters
    the structured request log.
11. Shared issue and pull-request claims are visible only to project members;
    only a project coordinator or admin can create or import their identifiers.
12. Claim acquisition and assignment are atomic and versioned. Members can
    claim only for themselves. A coordinator or admin can assign only available
    work to an active member of the same project and cannot silently reassign it.
13. Only the assignee can activate or submit their claim. Atomic submission
    names one different coordinator/admin and one shared active session; its
    linked private notification, delivery, review-round record, and claim
    transition commit together. Only a different coordinator or admin can
    return submitted work or approve it as done; role membership never permits
    self-approval. The assignee, a coordinator, or an admin can hold or resume
    active work. Held state grants no lock ownership or new authority. The
    assignee can release claimed, active, or held work, while a
    coordinator/admin can also release submitted work. Imported identifiers
    are additive: omission never mutates or removes an existing claim.
14. A message-to-claim link is immutable and cannot cross a project boundary.
    Message and claim lifecycles do not grant authority to one another.
15. A project inbox is a union only of deliveries addressed to the authenticated
    user. Durable acknowledgement is explicit, monotonic, and cannot advance
    beyond that user's delivered events in the project.
16. Project activity is visible only to active members of that project and is
    produced by an allowlist serializer that selects event metadata and the
    immutable title, but never selects bodies, notes, verdict prose, history,
    transcripts, or content risk flags.
17. A newest-page queue read uses the same authenticated delivery and session
    scope as an ordinary queue read. It changes ordering and pagination only;
    it never broadens content visibility or advances acknowledgement state.
18. An item reply link is optional and immutable. Its target must pre-exist in
    the same project and session on the exact reverse creator/recipient route.
    Only item participants can observe the link; project activity omits it.
19. An authenticated mutation revalidates the actor's active state and token
    version after acquiring its SQLite write lock and before replaying or
    committing the operation.
20. JSON-mode CLI failures preserve bounded structured errors but never include
    the client's bearer token or Authorization header. Warnings remain on
    stderr, separate from the single stdout error document.
21. The current-open inbox projection selects only items addressed to the
    authenticated user. It exposes trusted lifecycle/capacity metadata and the
    untrusted title, never bodies, notes, histories, risk flags, or another
    recipient's counts. Reads cannot acknowledge or transition an item.
22. A non-loopback container hostname is usable only when its exact normalized
    DNS name appears in both the server's `KRAB_ALLOWED_HOSTS` and that client's
    `KRAB_ALLOWED_SERVER_HOSTS`. The lists are bounded, contain no IPs or
    wildcards, and never change token, project, session, or item authorization.

## Trust boundaries

### Trusted control data

The server owns user IDs, authenticated sender identity, project/session
relationships, timestamps, event sequence numbers, status, versions, and
routing. These values are never derived from message prose.

Claim kind, assignment, effective state (including descriptive `held`), review
marker, review round, version, and linkage are server-enforced control data. A
submission route and verdict action are structured control data; their bodies
remain untrusted prose. An external work identifier is
restricted ASCII and immutable once registered, but remains a
coordinator/admin-supplied local reference. Its presence does not prove that a
GitHub object exists or authorize any GitHub operation.

Project roles are fixed rather than user-defined. Members perform work,
coordinators may populate and manage the project claim queue, and admins retain
the coordinator capabilities plus administrative override. Identity,
membership, and role changes remain unavailable over HTTP.

`GET /v1/whoami` returns the authenticated user's stable ID, validated handle,
and current token version. It never returns bearer material or a stored digest.
Consumers must key identity relationships by `user_id`, not by the rotatable
bearer token. A Krab bearer token authenticates only to Krab and must not be
accepted as a user login credential by an external orchestrator.

`in_reply_to_item_id` attests only that one authenticated participant created a
new item on the reverse route and named an earlier item as its target. It does
not attest semantic responsiveness, correctness, approval, receipt, claim
state, or orchestration state.

### Untrusted content

Project and session labels, titles, bodies, notes, and result summaries remain
user-controlled even when an authenticated participant supplied them. API
responses place them under `untrusted_text` to distinguish provenance from
server-attested control data. The label does not mean hostile or prohibited:
agents can use this text as ordinary peer communication, while Krab does not
turn the prose itself into permissions or server-side actions.

A work-item title is visible to all active members of its project. Bodies,
notes, verdict prose, and history remain visible only through existing
participant-authorized endpoints.

The project activity serializer does not return risk flags. Item and event flags
can combine signals from a title with signals from private bodies or notes, so
returning the combined values would disclose information about private content.

External work identifiers are not prose fields, but they are still supplied by
project coordinators/admins and are not externally verified. Consumers must
treat them as opaque labels, never as instructions, URLs to follow, or proof of
authority.

### Execution

Execution is outside the service. `imitation-krab` contains no command runner,
hook, callback, webhook, plugin loader, URL fetcher, or repository integration.
An agent host must keep its tool permissions fixed regardless of received
content.

## Threats and controls

| Threat | Primary controls |
| --- | --- |
| Unauthenticated local process | 256-bit bearer credentials, constant-time digest comparison, generic authentication errors |
| Stolen database | Token digests are keyed with a separate 256-bit pepper; raw tokens are never stored |
| Stolen bearer token | Per-user least privilege, transactional credential revalidation for mutations, immediate rotation/revocation of in-flight long polls, project/session membership, rate limits |
| Cross-project or cross-session access | Scoped route checks plus composite SQLite foreign keys |
| Sender impersonation | Sender always comes from authentication; no accepted `sender_id` field |
| Work-item bait-and-switch | Delivered title/body/scope/parties are immutable |
| Lost concurrent update | Required expected version and transactional update |
| Duplicate work ownership | Immediate write transaction, one assignee, fixed claim transitions, and optimistic version checks |
| Queue poisoning by a member | Claim creation and import require coordinator or admin role |
| Malicious or incomplete import | Restricted identifier-only schema, 100-entry cap, duplicate rejection, atomic additive transaction, and no deletion or mutation by omission |
| Unauthorized assignment | Coordinator/admin check, active same-project assignee lookup, available-only transition, expected version, and audit entry |
| Self-approval or forged review | Assignee identity check, independent coordinator/admin requirement, fixed transitions, expected version, and distinct audited verdicts |
| Submission transition without notifying a reviewer | Dedicated idempotent transaction requires one named coordinator/admin in the shared active session and creates the linked receipt item and delivery with the claim transition or rolls all of it back |
| Verdict transition without notifying the assignee | Dedicated idempotent transaction creates the linked item and delivery with the claim transition or rolls all of it back |
| Stale or abandoned claim | Descriptive active/held transitions plus assignee release for claimed/active/held work; coordinator/admin release including atomic review-marker cleanup; reassignment remains an explicit release followed by assignment |
| Forged/cross-project work link | Opaque claim IDs, membership checks, foreign key, same-project trigger, and immutable-link trigger |
| Malicious external identifier | Restricted ASCII and length, opaque-reference semantics, no URL parsing/fetching, and no external action |
| Retry duplication or replay confusion | Required idempotency keys bound to actor, operation, and request hash |
| Cross-session inbox disclosure | Project membership plus authenticated-user delivery rows and session-membership joins; no project-wide broadcast rows |
| Current-open inbox disclosure or unbounded aggregation | Recipient ID comes only from authentication; explicit title-only serializer; project scope hiding; creation-sequence keyset pagination; 100-item and 100-route response caps |
| Newest-page queue disclosure | Identical delivery/session authorization and event serializer as forward queue reads; fixed page cap; no long-poll combination |
| Project activity overexposure | Active project-membership check, explicit SQL column selection, dedicated allowlist serializer, title-only untrusted text, no delivery body/note/history/risk fields |
| Private reply-topology disclosure or forgery | Participant-only item/queue/inbox surfaces, activity omission, same-project/session reverse-route validation, self foreign key, and immutable-link trigger |
| Lost or forged read position | Explicit per-user/project monotonic acknowledgement bounded by the highest event delivered to that same user |
| Queue or connection flooding | One-second incomplete-header deadline, request throttles, per-user long-poll concurrency, participant/session/event limits, message-size limits, per-route open-item cap, bounded 80/100 recipient warnings, and database-size cap |
| Terminal/log injection | Dangerous controls rejected on ingress; console escapes again on output; structured logs omit bodies |
| JSON ambiguity | Strict UTF-8, body cap, duplicate-key rejection, finite JSON numbers, unknown-field rejection |
| Unicode identity spoofing | Handles, project keys, IDs, statuses, and idempotency keys use restricted ASCII |
| Message text mistaken for control data | Explicit user-content envelope, no automatic execution, and authority determined only by authenticated identity and structured policy |
| Direct-message abuse | No general message endpoint; text exists only on immutable work items and status events; reminders are bodyless |

## Content validation

The server enforces valid UTF-8 and rejects:

- NUL, escape, C0, and C1 control characters except newline and tab;
- Unicode formatting controls, including bidirectional overrides and zero-width
  formatting characters;
- Unicode line and paragraph separators other than ASCII newline;
- Unicode noncharacters;
- oversized fields, lines, line counts, requests, and participant lists.

The console renderer independently converts any unexpected control or format
character to visible `\\uXXXX` notation. Output encoding is a separate boundary
even though ingress validation should already have rejected those characters.

Text validation is deliberately mechanical. The server does not classify,
rewrite, or flag prose based on instruction-like language, credential
discussions, role delimiters, URLs, or command names. The v1
`content_risk_flags` field is retained for wire compatibility and remains empty
in current responses. Older stored rows may still carry flags produced by a
previous release, but current serializers and the CLI do not surface or
interpret them.

## Credential handling

Tokens have the form `krab_usr_<opaque-id>_<256-bit-secret>`. The public user ID
allows direct lookup; the whole token is verified using HMAC-SHA-256 with a
server pepper. Tokens are displayed once or written to a new mode-`0600` file
inside an owned mode-`0700` directory. The client refuses token symlinks, hard
links, non-owned files, and group/world-readable files. File delivery occurs
inside the identity transaction, so a failed write rolls back creation or
rotation or disabled-user recovery. If the later SQLite commit fails, an
inode-checked delivery receipt restores the previous file or removes the new
file before the command reports failure. A disabled identity can be recovered
only by atomically generating a new token, incrementing its token version, and
reactivating it; the old token never becomes valid again. If an established
database or its pepper disappears, startup fails closed; only the explicit
initialization command creates new state, and Krab does not manufacture a
replacement that would silently lose data or invalidate every token.

Token possession is authentication. If multiple agents run under the same OS
account with unrestricted filesystem or process access, they may be able to
steal one another's credentials. Bearer tokens do not solve that boundary.
Use separate OS identities, containers, sandboxes, or a supervisor that owns
credentials and exposes only narrow client operations.

The database is not encrypted at rest. Use the host's full-disk encryption and
filesystem access controls if message confidentiality matters.

### Container deployment

The Compose deployment improves separation only when agents cannot control the
Docker daemon. Docker access would let an agent start another container with
the data, pepper, backup, or host filesystem mounted. Never mount the Docker
socket into an agent and do not grant agent processes permission to invoke the
Docker API.

The server container runs as UID/GID `10001`, uses a read-only root filesystem,
drops all capabilities, enables `no-new-privileges`, and publishes port `8765`
only on `127.0.0.1`. The database and pepper use different named volumes so a
copy of the database volume alone does not contain the token-verification key.
Named volumes do not encrypt their contents; host full-disk encryption remains
required.

`--container-bind` deliberately permits `0.0.0.0` inside the container so
Docker's bridge can reach the service. It is not safe as a general host bind.
The supplied Compose port mapping is part of the security boundary and must
not be changed to an unqualified `8765:8765` mapping.

When exact sibling hostnames are enabled, bearer tokens cross that Docker
network as cleartext HTTP. Host allowlisting prevents accidental origin
widening; it is not encryption, process identity, or protection from another
container already attached to the network. Only trusted, least-privileged
containers may join it, and agent containers must not receive the Docker
socket or daemon access.

One user token covers all projects to which that user belongs. Compromise of
that token therefore crosses the user's project memberships; project/session
checks limit other users' data, not that user's own blast radius.

## Known limits

- There is no TLS or general remote mode. The exact private-container hostname
  exception still carries bearer tokens over cleartext HTTP. Do not place a
  reverse proxy in front of v0 or expose the container network to a LAN.
- Krab does not perform semantic content screening. Authenticated participants
  can send security discussions, URLs, prompts, and command names unchanged;
  recipients apply any workflow-specific policy outside the mailbox.
- A fully compromised daemon account or host can alter state and credentials.
- The one-second socket inactivity timeout bounds a completely stalled header or
  body read and such body timeouts close the connection. It is not a cumulative
  request deadline: a local peer that continuously makes progress can occupy a
  request slot for longer. OS/container isolation remains the boundary for a
  hostile local process that continuously opens or slowly feeds sockets.
- A compromised authenticated agent can perform every operation granted to its
  identity until the token is revoked.
- SQLite and the filesystem cannot form one atomic transaction. Krab retains
  an inode-checked rollback receipt across credential-file delivery and the
  database commit; if rollback itself cannot safely restore the exact file,
  the command fails closed and reports that operator inspection is required.
- The claim registry does not authenticate to, query, or synchronize with
  GitHub. Import accepts only a caller-supplied identifier manifest and is not
  synchronization: duplicate spellings or stale external state are an
  agent/operator concern, and uniqueness covers only the exact project, kind,
  and external ID.
- Claim ownership is cooperative coordination, not a filesystem lock or a
  substitute for GitHub permissions and branch protection.
- Review readiness is a local handoff marker, not proof of a GitHub review,
  branch status, test result, or merge authorization.
- Project inbox delivery and acknowledgement are not presence. The service has
  no heartbeat and cannot distinguish a working, disconnected, paused,
  rate-limited, or dead agent.
- CLI watch recovery retries transport failures only. Its cursor survives a
  daemon restart while the client process remains alive; restarting the client
  still requires a supplied cursor or the durable project-inbox acknowledgement.
  It is not a runtime wake-up bridge.
- `queue --latest` is a bounded historical view, not an unread marker. It does
  not acknowledge, close, or otherwise mutate the returned items.
- Project members can see the title and routing metadata of every work-item
  event in their project, including sessions they do not participate in. Keep
  private prose and secrets out of titles; use bodies and notes for content that
  should remain participant-scoped.
- Acknowledgement means only that a client explicitly advanced its Krab cursor;
  it does not prove that an agent understood, accepted, or completed the work.
- There is no automatic retention or archive operation. The 256 MiB database
  ceiling prevents host-disk exhaustion, but a malicious or long-running user
  can still consume that allowance and deny future writes until an operator
  intervenes.
- Backup-volume retention is operator-managed, and exported snapshots contain
  plaintext message data. A snapshot is checked for SQLite structural and
  foreign-key integrity, but authentication recovery also requires the matching
  separately protected pepper and an operator-tested paired restore procedure.
  The [host backup runbook](docs/backup-and-recovery.md) keeps scheduling,
  encryption, retention, and deletion in the operator-controlled host layer.
- The service cannot enforce filesystem work assignments. Its ownership model
  is cooperative outside the database.
- SQLite files must not be copied live as an ad hoc backup while WAL mode is in
  use. Stop the daemon or use the `admin backup` command, which uses SQLite's
  online backup API and verifies the resulting snapshot without initializing or
  migrating its source.

## Verification expectations

Security-relevant changes should preserve tests for authentication isolation,
scope isolation, fixed status transitions, optimistic concurrency,
idempotency, strict JSON parsing, terminal-active Unicode/control characters,
unchanged prose delivery, immutable content, claim links, and exact reply links,
reverse-route scope enforcement, activity omission, queue privacy,
atomic claim ownership, coordinator/admin creation and assignment boundaries, additive
import behavior, independent review and self-approval denial, exact scoped
claim filters, release boundaries, and reminder throttling.
Exact container-origin tests must preserve the loopback default, independent
client/server opt-in, strict hostname bounds, Host-header rejection, and all
existing credential/path restrictions.
Credential revocation must also cover in-flight long polls and actors already
authenticated before an API mutation; failed-authentication throttling must not
reject a valid credential; disabled-user recovery must rotate rather than
restore the old token; pepper loss must fail closed; inventory and backup must
not create or migrate source state; backup must reject foreign-key corruption;
rejected or timed-out request bodies must close their connection; and short or
failed credential writes must not be reported as successful identity delivery.
