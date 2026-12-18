# T-006 design record: SQLite job store and worker

**Status: PROPOSED design. Nothing here is implemented, tested or owner-approved.** T-006 is `BACKLOG` and has not been claimed. Its architectural direction was reviewed independently (owner-reported on 17 Dec 2026; the review texts are not in the repository). Merging this document records the design; it does not accept any decision in it (D-042 and D-043 in docs/DECISIONS.md stay PROPOSED until the owner marks them) and it does not make T-006 `READY`.

Spec references use "MS §n" (docs/MASTER_SPECIFICATION.md). The task entry is in docs/TASKS.md and docs/IMPLEMENTATION_TASK_GUIDE.md (T-006). Everything below was verified against the code on `main` 7098dac where it touches T-003, T-004 or T-005 (state machine, audit name and action rules).

## 1. Purpose and boundaries

Persist jobs in SQLite, apply versioned migrations, run a minimal dummy pipeline in a worker process, support cancellation, and make every state change audit-first and crash-consistent across two separate files: the SQLite database and the append-only audit log (D-018).

**In scope:** migrations; the job store; hashed idempotency keys; an allowlist of reason codes; audit-first transactions with crash reconciliation; cancellation; checkpoints; a single dummy worker with exclusive access; fail-closed start-up checks; a maintenance mode that other tasks can rely on.

**Out of scope (separate tasks or later):** durable approval and authorisation tracking for the policy gate (T-032); backup, restore and backup acceptance (T-020, requirements in section 11); any real approval path or authentication (the review interface, T-014); a distributed queue, multi-machine operation, or network access of any kind; the external head export procedure (D-032, T-031); MCP and external agents (T-033 and later).

**Note on size.** This design is larger than the usual phone-sized task (MS §15.3). The owner may decide to split the implementation into sequential PRs (store, then worker). Section 14 records that option (O-15). Until the owner decides, T-006 remains one task.

## 2. Why each mechanism exists

The guide rule is that leases, fencing, heartbeats and complex recovery need a demonstrated requirement and a failure model. They are therefore tied to requirements here.

| Mechanism | Requirement it serves | Failure it handles |
|---|---|---|
| Audit-first transaction, two-phase writer, reconciliation | The audit log and the database are two files with no shared transaction (D-018). Every state change must be audited (MS §4.5) and the audit log must never say a transition committed when it did not. | A crash after the audit append and before the database commit; a database restored from an older copy. |
| Hashed idempotency keys, reason-code allowlist | The audit log and database must hold no free text or caller secrets (AGENTS.md rules 7 and 9). | Raw keys or free-text reasons reaching storage. |
| Single-worker exclusion (lease, fencing) | Dashboard, worker and later bots are separate processes sharing one SQLite file (MS §4.1, §4.4). Two accidental workers would run a stage twice. | A second worker; a stalled worker resuming after another took over. |
| Heartbeat, bounded cleanup (`run_bounded`) | The lease is time-limited, so it must be renewed while start-up and long work run, and a stuck renewal must not hang the exit. | A lapsed lease; a stuck heartbeat thread. |
| Maintenance mode | T-020 needs a verifiable quiescent store for backups. | A backup captured mid-operation. |
| Strict head check | MS §4.5: a chain alone cannot prove tail deletion. | Truncated or stale audit log at start-up. |

**Simpler alternative (owner decision, O-13).** A single-worker exclusion by an exclusive OS file lock held for the worker's lifetime (released by the kernel when the process dies) needs no TTL, heartbeat, fencing, `run_bounded` or lease teardown. Its costs are platform-specific lock behaviour on Windows (unvalidated until T-020) and no takeover from a stalled but still-living worker (acceptable on one machine, where a living process keeps the lock). Sections 9 and 10 describe the retained lease design; if the owner chooses the file lock, sections 9.2 to 9.4 and 10 are replaced by a short lock section and the reconciliation, maintenance and writer rules (sections 5 to 8, 11) are unchanged.

## 3. Files

New: `core/migrations.py`, `core/job_store.py`, `core/worker.py`. Modified: `core/audit.py` (only a read-only `iter_entries()` returning an immutable verified `AuditSnapshot(entries, head_hash, head_seq)`; it takes the audit file's existing lock as `verify` does, verifies the whole chain, and raises `AuditCorruptError` on any failure). New tests: `tests/unit/test_migrations.py`, `test_job_store.py`, `test_job_reconcile.py`, `test_job_restore.py`, `test_job_confirm_race.py`, `test_job_cancel.py`, `test_job_keys_reasons.py`, `test_job_maintenance.py`, `test_worker_lease.py`, `test_worker.py`, `test_bounded_ops.py`, plus `tests/support/file_clock.py` and `tests/support/simulated_human.py`, and additions to `tests/unit/test_audit.py`. A handoff `docs/agent_handoff/T-006.md`. No edits to the ledger files, `docs/DECISIONS.md`, T-003 code, T-004 validation or T-005 code.

## 4. Data model (stdlib `sqlite3`)

WAL, `synchronous=FULL`, `foreign_keys=ON`, explicit transactions, parameterised SQL only, database path guarded inside the workspace, mode 0600, fault hooks injected for crash tests.
- `jobs(job_id, state, retries, failed_from, last_reason, last_idem, ...)`
- `job_transitions(job_id, n, from_state, to_state, reason, actor, idem, request, base, intent, audit_seq, audit_entry_hash, conf_state, committed_at)` with `UNIQUE(job_id, idem)` and `conf_state IN (0,1)`.
- `checkpoints(job_id, transition_n, stage, committed_at)` with `PRIMARY KEY(job_id, transition_n)`, a foreign key to `job_transitions`, and `stage IN ('ingest','extract','verify','review_ready','export')`.
- `pending_ops(intent PRIMARY KEY, base, job_id, created_at)`.
- `worker_lease(name PRIMARY KEY CHECK(name='worker'), holder, epoch >= 1, expires_at)` (microseconds, UTC).
- `maintenance(name PRIMARY KEY CHECK(name='store'), entered_at)`.
- CHECK constraints on `reason` (the five allowed codes) and `actor` (`worker`, `owner`, `system`). Loading any other value is `JobStoreCorruptError`.

## 5. Writer protocol

**Idempotency key privacy.** The raw key is validated with the T-003 key rule and never stored, audited or logged. The store derives `idem = SHA-256(b"articlaw-idem-v1\n" + job_id + b"\n" + raw_key)` (64 hex characters, which also satisfies the T-003 key rule) and passes that to `transition()`. The same raw key in two jobs gives unrelated hashes. Replay and conflict handling work across restarts using `UNIQUE(job_id, idem)` and the stored request hash. The audit object-hash name is `idem` (`key` is a forbidden name in `core/audit.py`).

**Reason codes.** `JobReason` is an enum: `stage_error`, `worker_interrupted` (target FAILED); `retry_requested` (retry from FAILED); `cancelled_by_owner`, `cancelled_by_system` (target CANCELLED); every other transition takes no reason. Callers cannot pass strings. The audit carries only `rsn`, a domain-separated hash of the code.

**Actors** are the labels `worker`, `owner`, `system`. An actor is an unauthenticated label; it is not proof of identity or authority.

**Two-phase writer.** Each create, advance and cancel runs as:
- *Phase 1* (own transaction): `INSERT` a `pending_ops` row with a random `intent` hash and the current head as `base`.
- *Phase 2* (own transaction): re-read the head. If it differs from `base`, delete the pending row and raise a retryable `StaleBase`. Otherwise: idempotency lookup, `transition()`, audit append (hashes `idem`, `request`, `lastc`, `intent`, and `rsn` when a reason exists), row writes (including a checkpoint where applicable), delete the pending row, `COMMIT`.
- *Phase 3:* append `job.store.committed` for the committed entry (section 6.3).

**Definitive transaction order for Phase 1 and Phase 2:** `BEGIN IMMEDIATE`; maintenance check; read the injected clock once while the lock is held; lease fence (worker-owned operations only: holder, epoch, `expires_at > now`); pending-operation and base checks; idempotency lookup; `transition()`; audit append (Phase 2); database writes; pending insert or delete; `COMMIT`. The lease fence is the first operation-specific step and precedes every operation-specific read, audit append and mutation. Error precedence follows the order: `MaintenanceMode`, then `LeaseLost`, then stale-base or missing-pending, then idempotency or state-machine errors. Owner operations (create, owner cancel) run the same order without the fence.

**Lock order everywhere:** SQLite write lock first, audit lock second, never the reverse.

## 6. Reconciliation and restore evidence

### 6.1 Reconciliation
After the lease is held, one `BEGIN IMMEDIATE` transaction takes the verified `iter_entries()` snapshot (taken after the lock, so no writer can be between its audit append and its commit), then:
1. Re-validates every committed transition against its audit event: sequence, job id, action (`job.created` for transition 1, else `job.transition.<state>`), outcome `ok`, actor, and exactly the expected hash set (`idem`, `request`, `lastc`, `intent`, plus `rsn` when a reason exists), and that each row's base equals the previous committed row's hash. Any mismatch is fatal with nothing appended.
2. Fails with `DatabaseBehindAudit` if any anchor, confirmation or later event references a hash the database does not hold as a committed row.
3. Marks an unmatched `ok` job event as aborted only with **positive evidence it never committed**: it started from this database's real last committed state; there is no confirmation for it and no later event references it as `lastc`; and either a committed sibling row exists with the same base and a later sequence, or the database holds a `pending_ops` row with the same `intent` and base. Events with no job-store references (such as the `launch_check` verification event) are never evidence in either direction. Otherwise the result is fatal `DatabaseBehindAudit`.
4. Appends one `job.transition.aborted` marker per eligible event (`aborted_entry` equals the event hash; idempotent), removes stale or resolved `pending_ops` rows, completes missing confirmations, and commits.

### 6.2 Anchors
At start-up (after reconciliation) and clean stop the worker appends `job.store.anchor` with `lastc` (the current committed head), `headchk` and `akind` (`start` or `stop`). Anchors are evidence only; an anchor whose `lastc` is not genesis or a committed row is `DatabaseBehindAudit`. A failed start anchor aborts start-up; a failed stop anchor only weakens restore evidence.

### 6.3 Commit confirmation
`job.store.committed` (`committed_entry` = the entry hash) is appended only inside a `BEGIN IMMEDIATE` transaction by one routine: read `conf_state`; if 1, do nothing; if 0, take the audit snapshot and, if a confirmation for that entry already exists, only set `conf_state=1`; otherwise append it and set `conf_state=1` in the same transaction. The SQLite write lock arbitrates writers and reconciliation, so no duplicate can be appended; a crash between the audit append and the commit is deduplicated next time by the snapshot check. Duplicate confirmations, a confirmed row without a confirmation, or an orphan confirmation are fatal.

### 6.4 Documented residual
Automatic marking can still be wrong only if a backup was captured mid-operation (a `pending_ops` row present), the original database is then lost, and the commit confirmation was never written. This needs three independent events and is pinned by a test. Until T-020 defines an accepted backup procedure, no one should restore SQLite from an unverified copy; any restored database is handled only by fail-closed reconciliation and the `DatabaseBehindAudit` operator runbook (stop all processes, keep both files, identify the newest correct database, restore it with the worker stopped, run reconciliation again; there is no force flag).

## 7. Cancellation

`cancel_job(job_id, *, key, reason, actor, lease=None)` runs the standard writer protocol. Legality is exactly T-003's: allowed from CREATED, INGESTED, EXTRACTED, VERIFIED, NEEDS_REVIEW, APPROVED and FAILED; refused (`IllegalTransition`) from EXPORTED, CANCELLED and SUPERSEDED. Allowed pairs: `cancelled_by_owner` with actor `owner`; `cancelled_by_system` with actor `system` or `worker` (worker-initiated cancel needs a valid lease). Audit action `job.transition.cancelled`. Cancellation is cooperative: stage work must be discardable until its transition commits; an `advance` on a cancelled job is refused and its result dropped. Cancel and advance are serialised by the write lock; whichever commits first wins. CANCELLED is terminal and persists across restarts.

## 8. Checkpoints

A checkpoint is the append-only record of each successfully completed stage, written in the same transaction as its transition and keyed by the transition pair: `(CREATED,INGESTED)` ingest, `(INGESTED,EXTRACTED)` extract, `(EXTRACTED,VERIFIED)` verify, `(VERIFIED,NEEDS_REVIEW)` review_ready, `(APPROVED,EXPORTED)` export. FAILED, CANCELLED, approval and every transition out of FAILED (retry, including FAILED to NEEDS_REVIEW) write none. A stage redone after a retry gets a new row. Retry keys derive from the persisted transition count, so a crash retry reuses the same key.

## 9. Worker, lease and start-up

### 9.1 Test-only approval boundary
T-006 ships no production approval path. The worker never references `JobState.APPROVED`, an approver callback, or any test helper. `advance` takes a worker stage, not an arbitrary target state, so no production path can produce an APPROVED transition. `tests/support/simulated_human.py` lives only under `tests/`, writes its APPROVED row and audit event itself by opening its own connection (re-implementing the hashing independently), uses actor `system`, and is checked by AST and import-boundary tests. Real authenticated approval belongs to the review interface task; the durable-policy task must not treat any T-006 row as approval authority.

### 9.2 Lease SQL (microsecond timestamps from the injected clock, read once inside each transaction)
- Acquire (`BEGIN IMMEDIATE`, maintenance check, clock): no row, insert epoch 1; `expires_at <= now`, update holder, epoch+1, expiry `WHERE name='worker' AND expires_at <= :now` (rowcount 1); otherwise `LeaseHeld`.
- Heartbeat: `UPDATE ... SET expires_at = MAX(expires_at, :now+:ttl) WHERE name='worker' AND holder=:me AND epoch=:epoch AND expires_at > :now`; rowcount must be 1, else `LeaseLost`. An expired lease is never revived; the worker must re-acquire (epoch bumps).
- Fence: `SELECT 1 FROM worker_lease WHERE name='worker' AND holder=:me AND epoch=:epoch AND expires_at > :now`.
- Release: `UPDATE ... SET expires_at=:now WHERE name='worker' AND holder=:me AND epoch=:epoch`.
- TTL is a positive integer (booleans rejected), default 60 seconds, at most one hour; heartbeat interval at most `ttl/3`. Owner create and cancel do not need the lease; only worker-driven advances are fenced.

### 9.3 Start-up order (fixed)
1. Acquire the lease (this checks maintenance mode, and while the lease is live `enter_maintenance()` is refused). Start the heartbeat (a beat at most every `ttl/3`) and renew synchronously at each phase boundary below.
2. Strict external-head comparison (section 9.5).
3. `launch_check()` inside one short transaction: pause the heartbeat quiescently, `BEGIN IMMEDIATE`, maintenance check, read the clock, fence, extend the lease in the same transaction, call `launch_check(log, path)` while holding the SQLite lock (lock order SQLite then audit), `COMMIT`. After the transaction ends, renew synchronously while the heartbeat is still paused and resume it only after the renewal succeeds. If `launch_check` returns `ok=False` or raises, roll back, release the lease best-effort and exit non-zero.
4. Reconciliation (section 6.1, a worker-owned fenced transaction).
5. Start anchor (separate fenced transaction).
6. Polling.

A lease is valid only until `expires_at`, so any lease loss or failed renewal makes the worker stop before its next audit append or database mutation, release best-effort, and exit with `LEASE_LOST_DURING_STARTUP`; it never proceeds on an expired lease and does not re-acquire within the same start-up. If maintenance mode is known active, the worker makes no lease-release write (it is a refused write and unnecessary: maintenance entry requires no live lease). A `MaintenanceMode` raised by any best-effort release is swallowed. `launch_check` is the one worker-initiated append outside a SQLite transaction on failure paths; it is a non-job-store event.

Crash/rollback limitation: the audit append and the SQLite transaction are two files with no two-phase commit. If the process dies after `launch_check`'s append and before `COMMIT`, the verification event survives while the lease extension is lost. This is harmless: the event carries no job-store references, reconciliation ignores it, and it proves only that verification ran.

### 9.4 Heartbeat quiescence and what a beat may do
`pause()` takes a gate that every beat holds for its whole duration, sets the paused flag, and returns only when no beat is in flight; beats that wake while paused do nothing. The worker issues `BEGIN IMMEDIATE` only after `pause()` returns. `pause()` waits at most `pause_timeout = busy_timeout + scheduling_margin` (defaults 5 s and 2 s; validated: margin at least 1 s, `pause_timeout` at least `busy_timeout + margin` and at most `ttl/3`).
A beat executes exactly: `BEGIN IMMEDIATE`, the maintenance `SELECT`, one injected-clock read, two `stopped` checks, the single heartbeat `UPDATE`, `COMMIT` or rollback, with fixed SQL constants. It makes no network call, user callback, logging I/O, audit access or other SQL. `busy_timeout` bounds lock waiting only; the remaining time is a few statements and one `fsync`, and `scheduling_margin` assumes it covers `fsync` and scheduling. A violation costs only liveness (the worker exits through the timeout path), never safety.

### 9.5 Head export
`WorkerConfig.head_export_path` and `require_head_export` (default True). Before `launch_check()` appends anything: a configured path that is missing, unreadable or invalid fails closed (the worker checks existence itself, because `launch_check` treats a missing path as no head); a log shorter than the exported head, or a different hash at the exported sequence, fails closed. With `require_head_export=True` the exported head must equal the current verified head exactly (a stale head fails) and a missing configuration refuses to start. With `False` (explicit early local and test mode) the worker reports `head_checked=False` and the existing warning `HEAD_EXPORT_NOT_CONFIGURED`, or `HEAD_EXPORT_NOT_STRICT` when a path is configured but only a prefix was compared. Any failure appends nothing and releases the lease. A strict start-up needs the external head refreshed after the previous run's last audit append; producing that refresh is the T-031 export task, so until it exists a production worker needs `require_head_export=False`. `head_checked=True` means the log matched a supplied head at that instant, not that the head file is itself protected.

## 10. Bounded operations (`run_bounded`)

Used only on failure and cleanup paths of the lease design. `run_bounded(fn, timeout)` runs `fn` on a short-lived daemon helper thread and decides completion versus abandonment through one decision cell.

### 10.1 The decision cell (normative)
- **State.** `PENDING`, `COMPLETED`, `FAILED`, `ABANDONED`; a private result slot; one mutex that protects every read and write of the state and the slot. A transition is a compare-and-set from `PENDING` under the mutex. The first transition wins and the state never changes again.
- **Helper.** When `fn` returns or raises, the helper takes the mutex. If `PENDING` it stores the result and sets `COMPLETED`, or stores the exception and sets `FAILED`. If already `ABANDONED` it discards the outcome. **After it records `COMPLETED` or `FAILED` the helper performs no resource access.** Its only later actions are releasing the mutex and returning. It does not remove its own registry entry: an entry is removed only after the thread is confirmed terminated (10.3).
- **Main thread.** The waiter is only a wake-up hint. After every wake-up the main thread takes the mutex and reads the state:
  - `COMPLETED` or `FAILED`: use the stored result or exception, even if the waiter reported a timeout.
  - `PENDING` and the actual monotonic deadline has not expired (compared with the injected monotonic clock, never the waiter's return value): release the mutex and wait again for the remaining time. An early or spurious wake-up never abandons.
  - `PENDING` and the deadline has genuinely expired: set `ABANDONED` under the mutex.
- **Meaning of `ABANDONED`:** the outcome is unknown, not "did not run". The main thread never retries, verifies or reasons from an abandoned operation. For the conditional lease release this is safe: it is idempotent and conditional on holder and epoch, and at worst the lease expires within one TTL.
- **Ownership.** The step's resource is wrapped in a guarded handle with exactly one owner at a time, changed only by the compare-and-set: the helper owns it while `PENDING`; `COMPLETED` or `FAILED` transfers it to the main thread; `ABANDONED` transfers it to the helper permanently. Access by a non-owner raises (`ResourceNotOwned` for the helper after completion, `ResourceAbandoned` for the main thread after abandonment). The close step runs only after a `COMPLETED` or `FAILED` release; after `ABANDONED` it is skipped and the main thread never touches that connection again. The worker connection is opened `check_same_thread=False` and used strictly by one thread at a time.
- **Late outcomes** are confined to the cell's private slot and read only by the main thread, under the mutex, after it observes a terminal state.

### 10.2 Failure-path cleanup and exit
When `pause()` or the join times out: set the irreversible `stopped` flag; call `interrupt()` on the heartbeat's own connection (best effort); declare failure (no `BEGIN IMMEDIATE`, no audit append, no `launch_check()`); then, in order, a bounded join attempt, the conditional lease release on the worker's own connection, close the worker's own connection, write one fixed line to stderr, and `os._exit(75)`. The heartbeat thread is a daemon thread that owns its connection; a timed-out join terminates nothing, so the **process** is what is terminated, by `os._exit`, never `sys.exit`. The library raises `HeartbeatStuck`; only the process-level entry point exits, and in-process tests substitute a recorder.
- The release, close and stderr steps run through `run_bounded` with deadlines `busy_timeout + margin`, `C` and `C` (`C` = `cleanup_step_timeout`, default 1 s, validated at least 1 s and at most the margin). Close and stderr are best-effort and cannot delay the exit.
- After `stopped`: no new beat may start; an already-running beat may commit, be interrupted or fail, executing its fixed statement set once; no heartbeat operation starts after it ends; no beat can revive an expired lease or change another holder's lease or epoch (the UPDATE requires holder, epoch and `expires_at > now`). A late beat can at worst extend this worker's own live lease, which the release then ends, or which expires within one TTL.
- **Bound:** the exit is initiated within `P + P + (B + margin) + C + C` of the `pause()` call (23 s with defaults), each term enforced by an abandon-after-deadline wait. This does not cover kernel process teardown or a thread holding the GIL indefinitely.

### 10.3 Helper registry lifecycle
`run_bounded` keeps ordinary production bookkeeping, with no test-only branch. **A helper never removes its own entry.** A helper that has left the registry but not yet terminated could be missed by teardown, so a handle stays discoverable until termination is confirmed:
- A registry (guarded by its own lock, separate from every cell mutex; a cell mutex is never held while taking it) maps thread identity to the `Thread` handle, step name and cell reference. An entry is added before the helper starts.
- An entry is removed only by a **reap**, which under the registry lock drops entries whose thread reports `not is_alive()` (or whose `join(timeout=0)` has completed). Reaping happens at the start of every `run_bounded` call, after the main thread observes a terminal state, and at the start of teardown. A helper that has recorded its outcome but is still unwinding therefore stays in the registry until a later reap sees it dead. Completed handles do not accumulate: after the helper ends, the next reap removes them, and the registry holds at most the helpers started since the last reap plus any stuck ones.
- The registry is capped (`MAX_HELPERS`, default 8, far above the at most three cleanup steps plus the heartbeat). The cap is checked after a reap, so finished threads never cause a refusal. A start beyond the cap is refused (`TooManyHelpers`) and treated as an abandoned step.
- Teardown (section 12) takes a snapshot of the registry under the lock after a reap and joins every snapshotted handle within its overall deadline; it never relies on a helper having removed itself. A thread still alive at the deadline is reported and sets the leak flag; its entry stays.
- A bounded ring (`deque(maxlen=16)`) keeps only the last step outcomes as `(step name, final state, requested deadline, exception type name)`, never exception objects, document content or secrets.
- Stuck helpers stay in the registry until they end or the process exits. The heartbeat thread is one long-lived handle owned by the heartbeat object; teardown joins it separately.
- Reaping touches no guarded resource, so it cannot change connection ownership, and it adds no wait: the cleanup bound in 10.2 is unchanged.

## 11. Maintenance mode and requirements for T-020

`enter_maintenance()`: under `BEGIN IMMEDIATE`, refuse if maintenance is already active, any `pending_ops` row exists, any `conf_state=0` row exists, or a live lease exists; otherwise insert the maintenance row. `exit_maintenance()`: require the row, delete it, commit; it is the single intentional exception to the guard, writes no audit event and touches no job data. `maintenance_active()` and a read-only `status()` (schema version, head hash and sequence, counts of pending and unconfirmed rows, lease live, maintenance active) are provided. While the row is present no `JobStore` operation other than `exit_maintenance()` commits a change or appends a job-store audit event: create, advance, cancel, both phases, lease acquire, heartbeat and release, reconciliation and worker start fail with `MaintenanceMode` at step 2 of the writer order, including from other processes. Maintenance is durable across restarts and persists inside any copy of the file; it does not stop raw SQLite writers or non-job-store audit appenders such as `launch_check`.

**T-006 does not implement backup, restore, manifests or backup verification.** T-020 must: use maintenance mode with every other writer stopped to obtain a quiescent file; use the SQLite online backup API, never a plain copy of a live WAL database; accept a backup only if integrity and foreign-key checks pass, the schema version is known, there are no `pending_ops` or `conf_state=0` rows, no live lease, the head matches, and the verified audit snapshot holds a `job.store.anchor` with `akind` stop and `lastc` equal to that head that is the last job-store event in the log (verification events and other non-job-store events ignored); decide and document the treatment of the maintenance row in the copy; never keep or use a rejected candidate; produce a manifest of hashes and counts only; restore with every writer stopped, keeping the damaged file aside, then run reconciliation.

## 12. Test plan (headline)

Every mechanism above has deterministic tests (barriers, an injected clock, a shared file clock for two-process tests, no sleeps for synchronisation) and mutation checks (temporarily break the code and confirm a test fails). Headline groups:
- Migrations from empty and repeated; parameterised SQL only; key and reason hashing vectors; canary scans of the database and audit file for raw keys or free text.
- Writer order and fence: exact recorded SQL/clock/audit order for Phase 1 and 2; fence before any operation-specific statement; precedence of errors; a two-process race where an expired worker's Phase 2 fails; mutations (fence moved or removed, clock read before the lock, `>` changed to `>=`).
- Reconciliation, confirmation race and restore: concurrent writers during reconciliation, mismatch battery, forced confirmation interleavings, the restore simulation (commit a final transition, restore an older database, run the real `launch_check`, reconcile: the transition is never marked aborted and the result is `DatabaseBehindAudit`), the pinned residual.
- Cancellation (all legal and illegal states, actor and reason matrix, races), checkpoints (retry, restart, no checkpoint on retry transitions).
- Lease and start-up: heartbeat never revives an expired lease; renewal keeps the lease past its original expiry; a maintenance attempt during paused head verification; `launch_check` inside the transaction cannot be interleaved by maintenance entry or lease takeover; no release write under maintenance; quiescent pause ordering; head-export cases (exact, stale, missing, invalid, forked, truncated).
- **`run_bounded` race tests** (all deterministic): helper-first interleaving (helper paused immediately before its compare-and-set, deadline fired, helper released: `COMPLETED` is used and the close runs despite a waiter timeout indication); main-first interleaving (release `UPDATE` executed, helper paused before its compare-and-set, deadline expired and `ABANDONED` set, helper released: close skipped, no retry, no main-thread access, `ResourceAbandoned` on attempted access); a spurious-wake-up test (the waiter returns early without time passing: the main thread keeps waiting and never abandons before the deadline); a no-helper-access-after-terminal test (the guarded handle records the accessing thread and order; no helper access after `COMPLETED` or `FAILED`); single-winner contenders. **Test barriers are placed immediately before mutex acquisition and never while the mutex is held; no hook is invoked under the mutex (a spy asserts this), and every test barrier has its own bounded timeout so a test fails with diagnostics instead of deadlocking.** Mutation checks must fail for: using the waiter's return value as the decision, abandoning on an early wake-up, unlocked state access, overwriting `ABANDONED`, access after abandonment, retry after abandonment, a hook invoked under the mutex, and the helper accessing the resource after recording.
- Registry lifecycle tests: completed helpers leave no entry (the live map is empty after many operations); the cap is enforced; the outcome ring is bounded and holds no exception objects; a stuck helper stays visible until it ends.
- **Heartbeat and exit tests:** quiescent pause (an in-flight beat completes before the worker's `BEGIN IMMEDIATE`; nothing starts while paused; renewal happens before resume; failed renewal leaves the heartbeat stopped); pause-timeout cleanup (late completion extends then the release ends the lease; interrupted beat; a stuck beat never completes; beat not yet started; config bounds); the post-`stopped` invariants stated above; bounded cleanup deadlines (join, release, close, stderr, each abandoned independently and the exit still reached; close skipped after an abandoned release); beat-body whitelist and no-I/O checks.
- **Authoritative termination proof:** run the worker as a subprocess using `subprocess.Popen` consistently; after the injected timeouts, `proc.wait()` returns, `proc.poll()` is not `None`, and `proc.returncode == 75`; the lease row is unchanged and no audit event was appended. In-process variant: `os._exit` is replaced by a recorder that raises a private exception; asserts code 75, no `sys.exit`, nothing after the exit call.
- **In-process teardown (bounded, `Q5f-inproc`):** the fixture `finally` sets `release_beat` first, then other helper hooks; takes one overall deadline `monotonic() + T` (`T` a test-only constant, default 10 s); reaps, snapshots the registry, then joins the heartbeat and each snapshotted helper handle (including any that already recorded a terminal state but have not yet terminated) with `join(timeout=remaining)`; if any thread is still alive it does not wait further and touches no connection, and fails with the thread names and idents, stacks (`sys._current_frames()` and `traceback.format_stack`), the registry and outcome ring, hook states, the last 20 SQL statements per connection and the guarded-connection owner and in-use state, then sets a session-level `leaked_thread` flag so a later autouse fixture fails further in-process worker tests immediately with a pointer to the first failure. Only when every thread has finished does the single teardown thread close the test-owned connections and the worker's guarded connection, one at a time; a concurrent-use detector raises `ConcurrentUse` if two threads enter one connection, and the test asserts it never fires. Finally `os._exit` is restored and no thread named `articlaw-heartbeat` or `articlaw-cleanup-*` may remain beyond the baseline. Tests: normal cleanup; an injected unreleased thread (failure within `T`, diagnostics, no connection closed, leak flag set, the next in-process test fails fast). Mutations: unbounded join, premature close, missing diagnostics, continuing without the leak flag, a helper removing its own entry before it terminates. A further test holds a helper alive after it records `COMPLETED` (the hold is placed after the cell mutex is released, never inside it) and asserts teardown still finds and joins it, and another asserts completed handles are gone after a reap across many runs.
- **Test-double consistency (issue found while reconciling):** now that an early wake-up never abandons, a fake waiter that returns immediately without time passing would make the main loop spin forever. Test doubles must therefore share one `Timeline`: a waiter's simulated "timeout" advances the injected monotonic clock by the requested time, while a "spurious wake-up" returns without advancing it. The subprocess worker test uses the same `Timeline`.

## 13. Known limitations and residuals

Restore residual (section 6.4); `launch_check` append outside the transaction on failure paths and the survived-audit-event-after-rollback case (section 9.3); a strict head check needs T-031 to refresh the external head; `fsync` latency is assumed within the scheduling margin; the bound in section 10.2 excludes kernel teardown; in-process forgery by anyone able to write both files is not prevented; maintenance mode does not cover raw writers; heuristics for any later backup acceptance belong to T-020. No claim of Windows behaviour is made (T-020).

## 14. Open owner decisions

1. **O-13: single-worker exclusion.** Keep the lease, heartbeat and `run_bounded` design (reviewed in direction), or replace it with an exclusive OS file lock (section 2) and drop sections 9.2 to 9.4 and 10. Until the owner decides, T-006 should not be marked `READY`.
2. **O-15:** whether to split T-006's implementation into sequential PRs: (a) migrations, store, audit-first writer, reconciliation, cancellation, checkpoints and a synchronous dummy pipeline; (b) worker, lease, heartbeat, maintenance and bounded cleanup. A split needs a recorded owner decision and, if new task IDs are wanted, the owner assigns them; this record does not invent them.
3. Default `require_head_export=True` (a production worker cannot start strictly until T-031 delivers the export), the one-hour TTL cap, and exit code 75.
4. Confirm that enter and exit of maintenance remain unaudited in T-006.
