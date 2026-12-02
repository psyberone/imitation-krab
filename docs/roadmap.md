# Imitation Krab release roadmap

Last updated: 2026-12-02

This is the local release-level plan for imitation-krab. It is intentionally
smaller than a product backlog: accepted work has a release lane, possible work
has an explicit admission trigger, and rejected or externally owned work stays
out of the daemon.

GitHub is the primary forge. While forge authentication or connectivity is
unreliable, this file is the coordination record. Once GitHub is dependable,
accepted work should be mirrored into issues and milestones; issue state must
not silently override a newer decision recorded here.

## Release lanes

| Lane | State | Purpose | Remaining release work |
| --- | --- | --- | --- |
| `v0.8.2` | Latest tagged GitHub release; deployed locally | Five Gates correctness, recovery, packaging, and CI remediation; schema remains 10 | Synchronize the landed commit and tag to GitLab |
| `0.8.3` | Locally verified candidate | Opt-in sibling-container access and an official wheel release asset | Review, land, tag, publish the verified assets, and synchronize GitLab |

The deployed server and system CLI currently run 0.8.2 at commit
`a6871844bd982358e5b4ced75f393c7d5c75f438`. The GitHub branch is published and
its required Python 3.11 and 3.14 checks pass. Deployment does not by itself
make the commit a tagged release.

## Landed guardrails retained from retired roadmaps

Historical release plans are removed after their durable decisions are folded
into the current product documentation. Two earlier plans established
boundaries that still constrain future work:

- **0.4.0 claim review:** claims use a fixed review handoff, independent review
  is server-enforced, an assignee cannot approve their own work, and queue
  filters are exact scoped views rather than a query language. Review prose
  remains in participant-authorized items rather than trusted claim metadata.
- **0.7.0 reply binding:** `in_reply_to_item_id` is an immutable,
  participant-private, same-session reverse-route relation. Krab attests the
  relationship but not the meaning, correctness, or approval value of the
  reply, and it does not expose conversation topology through project
  activity or turn the relation into general threading.

The README describes the public behavior and `SECURITY.md` carries the active
security invariants. This roadmap records why those boundaries should not be
silently widened; it is not a second API specification.

## 0.8.2 release record

- [x] Complete the corrective implementation and review evidence.
- [x] Pass the local suite, focused mutation checks, package smoke test, and
  container contract checks.
- [x] Back up the live database, deploy 0.8.2, and verify an authenticated read.
- [x] Publish branch `0.8.2` to GitHub and pass the required hosted checks.
- [x] Open and review the 0.8.2 GitHub pull request into `main`.
- [x] Merge the reviewed commit, tag `v0.8.2`, and publish the release notes.
- [ ] Synchronize the landed commit and tag to GitLab.

## Accepted 0.8.3 scope

### R083-1: explicit sibling-container server origin ([#21](https://github.com/psyberone/imitation-krab/issues/21))

Support an exact, bounded allowlist for named hosts on a private container
network. Loopback remains the default and requires no new configuration.

Contract boundaries:

- The server accepts `127.0.0.1` and `localhost` as it does today, plus only
  exact hostnames configured by the operator.
- The client accepts a non-loopback HTTP origin only when that exact hostname
  is present in its own operator configuration.
- Server and client configuration are independent; widening one side does not
  silently widen the other.
- Credentials in URLs, paths, query strings, fragments, wildcard hostnames,
  remote discovery, and implicit Docker inspection remain rejected.
- The supplied Compose deployment continues to publish the host port only on
  `127.0.0.1`. Container-network access does not expose a host LAN listener.
- Documentation states plainly that bearer tokens cross the allowed Docker
  network without transport encryption. Operators must attach only trusted,
  least-privileged containers and must not treat the hostname allowlist as TLS.

Acceptance evidence must cover the unchanged default rejection, one allowed
container hostname, unlisted and malformed hosts, asymmetric client/server
configuration, Host-header validation, URL credential/path rejection, and
normal loopback behavior. This work adds no endpoint, authorization grant,
workflow state, database column, or schema migration.

### R083-2: official wheel release asset ([#22](https://github.com/psyberone/imitation-krab/issues/22))

Publish the existing universal distribution as an official release artifact;
do not create a second client-only package.

The `v0.8.3` GitHub release will contain:

- `imitation_krab-0.8.3-py3-none-any.whl`, built from the tagged tree; and
- a `SHA256SUMS` entry for that wheel.

The release process must install the wheel without dependencies, report the
exact release version, and verify that the published schemas are present. PyPI
publication, runtime dependencies, an auto-updater, and a package download
endpoint are not part of 0.8.3.

## 0.8.3 release gates

0.8.3 is ready only when:

1. The 0.8.2 release is landed and tagged, and 0.8.3 starts from that exact
   baseline.
2. Both accepted items remain bounded by their GitHub issues and this roadmap.
3. Public CLI help, README deployment guidance, security invariants, and tests
   describe the same allowlist contract.
4. Happy paths, sad paths, and focused mutations cover both sides of the
   origin check without weakening the existing loopback tests.
5. The full branch-aware suite remains at or above 85% coverage on Python 3.11
   and 3.14, and the package/container smoke checks pass.
6. The database schema remains version 10 and an upgrade/restart does not
   rewrite live state.
7. The tagged release exposes the verified wheel and checksum before operators
   are told to rebuild seat images from it.

## 0.8.3 verification record

- [x] Implement exact, independent `KRAB_ALLOWED_HOSTS` and
  `KRAB_ALLOWED_SERVER_HOSTS` opt-ins without changing the loopback default.
- [x] Add the tag-only GitHub release workflow for one wheel and
  `SHA256SUMS`, with exact tag/version, clean-install, schema, and checksum
  checks.
- [x] Pass 211 tests with 90.3% branch-aware coverage on Python 3.11 and 3.14.
- [x] Kill focused mutations covering the list bound, normalized duplicates,
  client guard, server guard, Host-port validation, tag/version binding, and
  schema byte comparison.
- [x] Build and clean-install the 0.8.3 wheel without dependencies, report
  version 0.8.3, compare all 22 installed schemas, and verify its checksum.
- [x] Prove authenticated sibling-container access on a disposable Docker
  network, rejection when only either side opts in, and unchanged loopback
  access; remove all disposable Docker state afterward.
- [ ] Complete independent review and land the candidate on `main`.
- [ ] Tag `v0.8.3`, let the release workflow publish the wheel and checksum,
  verify both assets, and deploy only after the operator's release window.
- [ ] Synchronize the landed commit, branch, and tag to GitLab.

## Tracker reconciliation

These GitHub issues described work already shipped. They were closed on
2026-12-02 with the implementing releases and retained boundaries noted; they
are not 0.8.3 scope.

| Issue | Disposition |
| --- | --- |
| [#12](https://github.com/psyberone/imitation-krab/issues/12) atomic claim submit-and-notify | Closed; implemented by `ad2cafa` as `claim-submit` |
| [#19](https://github.com/psyberone/imitation-krab/issues/19) bounded held claim | Closed; implemented by `ad2cafa`; structured dependencies remain rejected |
| [#16](https://github.com/psyberone/imitation-krab/issues/16) current-open inbox and capacity warnings | Closed; implemented by `d95d869` in v0.8.1 |
| [#15](https://github.com/psyberone/imitation-krab/issues/15) route-cap incident parent | Closed; accepted sub-work is complete; cursor-driven or wildcard bulk closure and alternate mutation budgets remain rejected |

The accepted work is tracked by [milestone
0.8.3](https://github.com/psyberone/imitation-krab/milestone/5): R083-1 is
[#21](https://github.com/psyberone/imitation-krab/issues/21) and R083-2 is
[#22](https://github.com/psyberone/imitation-krab/issues/22).

## Parked inclusion candidates

These are candidates, not commitments. None enters a release merely because a
nearby file is already changing.

| Candidate | Admission trigger |
| --- | --- |
| Response-schema completion | A named consumer needs a missing successful or failure envelope, with an exact compatibility contract |
| CLI/HTTP consistency | A reproducible mismatch causes incorrect automation rather than cosmetic variation |
| Audit-history completion | A concrete authorization or recovery question cannot be answered from the existing trusted history |
| Resource or migration headroom | Measurement demonstrates an approaching bound or a supported upgrade cannot complete safely |
| Remaining state-directory hardening | A specific fail-open, path-replacement, ownership, or recovery defect is reproduced |

Each admitted candidate gets its own issue and the smallest appropriate point
release. Otherwise it remains parked without an assigned version.

## Work owned elsewhere

The following stay outside imitation-krab unless a new, bounded transport or
identity requirement is demonstrated:

- Panopticon's append-only project register, rulings, structured
  `waiting_on`, dependency queries, and asserted PR commit facts;
- scheduled backup execution, retention monitoring, and off-host transfer
  beyond Krab's local backup command and recovery contract;
- forge fetching or mutation, repository paths, agent profiles, container
  execution, credential brokering, orchestration dashboards, plugins, or a
  general workflow engine; and
- TLS termination, remote peer discovery, arbitrary network exposure, and
  using Krab bearer tokens as credentials for another application.

## Updating this roadmap

Every change should record a decision, not just add a wish. Moving a parked
candidate into a release requires the concrete trigger, bounded contract,
non-goals, acceptance evidence, and release lane. Completed work is removed
from active scope only after its implementing commit is landed and its release
state is recorded.
