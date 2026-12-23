# DGA v2 / R2 engineering log

Baseline: `d340def9799798e7135e7d17f16267939808db24`, confirmed 2026-12-23.
Local test interpreters: Python 3.12.15 and 3.13.5, discord.py 2.7.1. This document and tests
refer to **synthetic** inputs. Nothing here certifies an operator's guild.

## Checklist

- [x] 0. Capture the v1 registration surface, known counterexamples, migration
  and backup rehearsal. Establish an offline CI lane.
- [x] 1. One durable request, scoped controls, dispatch fence, crash recovery
  (synthetic transport; repeat for live adapter and additional tools).
- [x] 2. Direct vs ordinary attention; scheduling; immutable, bounded inference.
- [x] 3. Private application → decision → verified role → due review.
  `python -m src.dga demo` is a temporary-database rehearsal with a scripted
  model and simulated Discord retaining the remote write across app instances.
  It interrupts the worker after the grant, not the whole operating system.
- [x] 4. Scoped Discord tools, registry inventory, layout diff and convergence.
  Operational limitations and intentionally narrowed tools are release notes,
  not a promise that every old signature is still executable.
- [x] 5. Structured Council, delegation, policy and measurable objectives.
- [x] 6. Public research and versioned artifacts with independent disclosure gates.
- [x] 7. Dashboard, composition, cutover runbook, offline release-gate evidence.
- [ ] Separate operator gates: approved provider quality/terms, isolated test
  guild, deployment-specific restore, supervised cutover and rollback decision.

The runnable paths now start at `src.main` or `src.dga.__main__` and converge
in `src.dga.app.App`. The build allowlist excludes v1 launch paths, credentials,
host data and generated files. Read [the operating procedure](operations.md)
before any live action and [the evidence matrix](acceptance.md) for test scope.

## Baseline

`src.main.Application` loads operator settings, then `AgentManager.initialize`
owns migrations, collectors, per-bot tool registries and shared inference.
`on_message → MessageCollector → TaskQueue → Agent` is the active path, not
the alternative `EventHandler`/`MessageProcessor` approval flow. Replies, tool
progress, Council, interaction replies and command synchronization also write
outside the registry. The queue only restores retry rows and drops their
payloads. A missing batch/handler can look like a success. `SAFE` includes
sends, threads and invitations. `discord_tools copy.py` was an unimported
12-class draft, not a second active catalog. The 86 actual registered names
are the parity baseline. v1 can be inspected in Git without executing it.

### Counterexamples captured before replacement

All data were synthetic. A second Python process restored the retry row only
after the first exited abruptly with three committed states. Other checks used
in-memory SQLite, fake channels, fake model responses and selected v1 methods.
These observations define regression inputs, **not** outcomes to preserve.

| Scenario | v1 observation | R2 gate |
|---|---|---|
| queued + processing + retry across restart | only retry loaded, agent not called, marked completed | T05/T32 |
| no registered task handler | completed | T32 |
| timeout during reply | second send attempted | T11 |
| truncated tool JSON | no matching result | T10 |
| one assistant message with five calls | five orphan results after compaction | T13 |
| `do not approve` and two timeouts | approved | T38 |
| one of two role assignments fails | blanket success | T41 |
| directed observation for A and B | B discarded | T33 |
| channel B mentions while subscribed to A | mixed audience prompt | T34 |
| callback fails after marking batch | redelivery suppressed, zero tasks | T31 |
| sentinel in fake webhook credential field | reached model and DB | T35 |
| second migration statement fails | table remains, version missing | T42 |

## Decisions

**ADR-01 — isolate the store.** Four SQLite migrations exist. `pg_connection.py`
does not; installing the optional driver is not backend support. The production
backend is unknown. Use a separate, explicitly initialized v2 SQLite database,
not a destructive migration or automatic fallback. Quarantine legacy payloads,
credentials, unscoped memories and incomplete work. No writer switch on restore.
The database owns delivery, not a RAM queue. A dedicated DB thread runs short
transaction callbacks; no remote call can await inside such a transaction.

**ADR-02 — one authority boundary.** Models can propose actions and adjudicate
petitions. They cannot choose the authenticated bot, elevate their own scope,
waive review, infer privileges from chat or certify a write. The executor
rechecks scope and records intent before handoff. Results with ambiguous
attribution stay explicit. Only ordinary activity needs a Decision Model.

**ADR-03 — review before cutover.** The sample is unarmed and does not read
production settings. Running CI, replaying an event or opening a dashboard
must not start a bot or send a provider request. A live acceptance test,
external model quality evaluation and production restore are separate decisions.

**ADR-04 — scoped snapshots.** The DB stores a canonical occurrence and separate
delivery data per recipient. A decision claim freezes compatible event IDs;
subsequent activity cannot silently alter the model input. A direct request
does not depend on classification. Full serialized UTF-8 bytes plus overhead
are a conservative fallback budget, not a vendor tokenizer. Include the latest
complete exchange, task checkpoint and effect ledger before optional narrative.
No generated free-text summary is authoritative.

**ADR-05 — role attribution and notifications.** A case binds actor, requested
role option, mandate digest and revision. Only approved cases produce a grant.
Read the actual permissions again before dispatch; pre-existing or uncertain
membership is not evidence DGA may automatically revoke. Withdrawal racing a
grant creates a reconciliation obligation. Applicant-visible status is a narrow
private projection, not the internal decision log or a public fallback. The
first proactive objective repairs missing trial-review schedules, without
polling an LLM on healthy state.

**ADR-06 — Discord writes.** Keep discord.py for Gateway and interaction
acknowledgements. Its internal HTTP retries can span multiple wire attempts.
Use a fixed-origin single-attempt bot REST adapter for runtime effects instead,
including explicit guild-only command registration. Recheck actual guild,
channel, permissions and hierarchy; count wire attempts separately. The
dashboard never receives the client, token or raw HTTP payload. An unknown
create without an attributable ID is blocked; a name match cannot prove it.
Layout binding uses stable logical keys with a pre-state fingerprint; never
delete omitted resources or silently overwrite external changes.

**ADR-07 — one bounded advisory round.** Freeze the electorate, quorum,
required voters, deadline and evidence. Exact independent ballots use a
strict majority of all eligible voters. One read-only specialist is the
same mechanism with one voter. No recursive delegation or public discussion
transcript. A callback lets the owner decide and use the normal executor.
Ordinary policy revisions also require a separate, scoped enactment; they
cannot alter protected settings. Recurring objectives have an expiry, maximum
count and cadence, with missed occurrences coalesced into one.

**ADR-08 — conservative egress.** Configured SearXNG is an operator-selected
search endpoint. Only explicitly public research scopes can issue minimal
queries grounded in a public brief. Public fetch separately checks every
redirect, pins the DNS set into the connector, checks the selected numeric
socket destination, rejects content encodings, and bounds bytes and time.
The sanctioned Discord attachment path requires journal provenance and a
fresh message check. Text artifacts use generated blob IDs, immutable
versions, compare-and-swap metadata and authenticated dashboard exports;
no arbitrary host paths, archives or executable plugins.

**ADR-09 — independent cutover gates.** A separate SQLite sidecar prevents
two local services opening the same store. Live startup also requires an
explicit list of guilds and takes per-guild OS-user locks. Passive shadow
has a separate store, no Discord client, and no external processing by
default. A separately opted-in numeric-loopback provider can run a sanitized
mirror. Restore holds all previous work for operator reconciliation, invalidates
downloads and does not automatically authorize a historical revocation.

**ADR-10 — contract changes are visible, not aliases for unsafe behavior.**
The [inventory](tools.md) enumerates actual names, handlers and current
schemas. Decline unbounded member pruning. Never send an unsolicited DM:
the private notice outbox requires a single expiring /ask opt-in, an
authenticated recipient and a verified private channel. A notification cannot
replay a grant. Optional vision/emoji tools require authorized attachment IDs,
validate bounded single-frame images, and never give the model a signed URL.
