# Korra Hazard Detection and Resolution (Project 16)

Lia Surguladze · COMPE 475, Fall 2026

Project 16
extends the Project 15 five-stage pipeline (`PIPELINE.md`) and does not add the
multiprocessing of Project 17.

Code: `korra/src/korra_pipeline/` (`hazards.py` is new; `contracts.py`, `supervisor.py`,
`resources.py`, `stages.py`, `pipeline.py`, `timing.py`, `cli.py` are extended) ·
Tests: `hazard_tests.py` (`korra-pipe hazards`, `korra-pipe hazard-eval`) ·
Diagrams: `diagrams/p16/`.

---

## 1. Hazard model (Section 1)

In Project 15 overlapped requests were kept correct *implicitly*: a semaphore blocked, a
for-loop ran the producer step first, and the route was fixed before anything was
dispatched. Project 16 makes every unsafe condition an **explicit control event**: it is
detected **before** the unsafe access or completion, gets a class and a priority, is
resolved with a named strategy, and is written into the request's trace
(`PipelineResponse.pipeline.hazards`) and the routing log.

To make data and control hazards real (not just theoretical), Project 16 adds two things a
CPU also has:

- **Multi-issue S4.** All work items of a request are issued at the same time (Project 15
  ran them one after another). Independent items now overlap, and a consumer item can
  start before its producer has finished, which is exactly when a RAW hazard appears.
- **Requests can change in flight.** The caller can **amend** (new text) or **cancel** a
  request while it is in the pipeline. This is Korra's version of a branch that resolves
  differently than the path already being executed.

### 1.1 The three classes in Korra

| Class | CPU meaning | Korra meaning | Shared state at risk |
|---|---|---|---|
| **Structural** | two instructions need one hardware unit in the same cycle | two work items need one capacity-limited resource at the same time | `student_db` (1 connection), `file_stats_tool` (1 C binary), `samples_store` (2 readers), `routing_log` (1 writer) |
| **Data** | an instruction reads a register an earlier one has not written yet (RAW) | a consumer work item needs a value a producer item has not produced yet (C1: `w1 = database.verify_references` reads `course_codes`/`emails` written by `w0 = code.extract_references`) | the producer's result (scoreboard entry, output latch, committed result slot) |
| **Control** | the next instruction depends on a branch that is unresolved or mispredicted | the path of a request is unresolved (ambiguous, router failed) or **changes** after work was issued (amend, cancel) | the request's route, its work items, their results, the final response |

### 1.2 State and identifiers used for detection

| Identifier / state | Format / owner | Used to detect |
|---|---|---|
| request id, `seq` | `Q-<seq>-<hex>` (fixed ids `Q-H01A` in tests); supervisor | structural priority (oldest = lowest `seq` first) |
| **path epoch** (new) | integer, 0 at admission, +1 per accepted amend; supervisor; copied into every interstage record (`Envelope.path_epoch`) | control: a record or item whose epoch is not the request's current epoch is **stale** |
| work item id | `<rid>/S4/w<step>` for epoch 0, `<rid>/S4/e<epoch>.w<step>` after an amend (never reused) | control (stale item), data (producer/consumer), ledger (ends once) |
| stage instance id | `<rid>/S<n>`, replayed stage `<rid>/e<epoch>.S<n>` | unique trace rows after a reroute |
| `depends_on_item` | set by S3 from the plan (`PlanStep.depends_on`) | data: who is the producer |
| **scoreboard** (new) | `HazardUnit._pending` (producer still to come), `_latch` (value published, commit time) | data: producer `pending` / `published` / `committed` / `failed` |
| resource table | `ResourceManager`: capacity, `in_use`, holders, ordered waiting list | structural: `in_use == capacity` at request time; holder known |
| cancel flag, `committing` | `RequestState.cancelled`, `RequestState.committing` | control: cancel; amend/cancel after the commit point is refused |
| work-item ledger | supervisor `issued`, `started`, `finished`, **`squashed`** (new) | every item ends exactly once (finished or squashed); a late result of a squashed item is refused |
| `result_items` (new) | `ProcessRecord.result_items`: work item id per result | S5 stale-path guard checks each result's epoch |
| signals | hazard-unit named events with first-fire time (`granted:<wid>:<res>`, `published:<wid>`, `committed:<wid>`, `detected:<class>:<rid>`, `working:<stage>:<rid>`, `committing:<rid>` ...) | evidence that detection happened **before** the unsafe point; deterministic test triggers |

### 1.3 Hazards vs ordinary errors vs ordinary delays

A condition is a **hazard** only if ignoring it could make Korra return a *wrong* or
*corrupted* result (two users on one connection, a consumer using an empty value, an answer
built from a path the caller abandoned). Everything else keeps its Project 14/15 handling
and is **not** recorded as a hazard:

| Situation | Category | Why | Handled by |
|---|---|---|---|
| `student_db` at capacity when an item asks | **structural hazard** | without the arbiter two items would share one connection | stall (§2) |
| consumer issued before its producer finished | **data hazard** | without the check it would query an empty reference list | scoreboard (§3) |
| request amended / cancelled after work was issued | **control hazard** | old-path results would reach the answer | flush + reroute / cancel (§4) |
| ambiguous request, router exception | **control hazard** (path unresolved) | issuing on a guess would run the wrong agent | no dispatch / retry |
| agent returns `not_found`, `privacy`, `tool_failure`, `file_not_found` | ordinary **error** | the result is correct; it says "no" | Project 14 contract (step result) |
| unsupported / injection / write request | ordinary **refusal** | a policy decision, the path is known | Project 14 router |
| a stage is slow, a queue is full (backpressure) | ordinary **delay** | nothing is shared incorrectly; it is only later | Project 15 queues (stall noted on the stage row) |
| invalid caller, empty text | ordinary **input error** | rejected in S1 | Project 12 validation |

Only one ordinary error becomes a hazard: if the *producer* of a data dependency fails, the
consumer's input is invalid, so that is the data hazard `producer_failed`.

### 1.4 Detection table

Priority: **control (1) > data (2) > structural (3)**. When several apply to the same work
item, the higher one is checked and served first (§1.5).

| Kind | Class | Triggering condition (observable) | Affected state / resource | Detection point | Pri | Resolution | Evidence |
|---|---|---|---|---|---|---|---|
| `resource_busy` | structural | item asks for resource `r` and `in_use[r] == capacity[r]` (or an older waiter is queued) | `r`, holder item | `ResourceManager._acquire`, **before** the grant | 3 | `stall` (oldest seq first); `timeout_release` after `resource_timeout_s`; wait abandoned if the path turns stale | H01–H05, H16, H22 |
| `raw_pending_producer` | data | consumer issued, `depends_on_item` set, producer state ≠ `committed` | producer value, consumer's params | S4 `_item`, **before** the consumer claims any resource | 2 | `stall_then_forward` (forwarding on) / `stall_until_commit` (off) / `forward` | H06–H08, H10, H18, H22 |
| `producer_failed` | data | producer ended with status ≠ success, or timed out / was squashed | consumer input | S4 `_item`, when the scoreboard releases the consumer | 2 | `squash_consumer` (`dependency_failed`, agent never called) | H09, H10 |
| `route_unresolved` | control | S2 decision is `ambiguous` (operand missing) | route, plan | S2 | 1 | `no_dispatch` (bubble + clarification) | H11, H22 |
| `decision_failed` | control | the routing agent raised (transient) | route | S2 | 1 | `retry` (1 retry, 20 ms backoff) / `retry_exhausted` → `decision_failed` error | H12, H13, H22 |
| `route_changed` | control | `record.path_epoch < request.epoch` | old work items, old results | entry of S2, S3, S4, S5; S4 exit; S5 commit point | 1 | `reroute` (nothing issued yet) / `flush_reroute` (squash, drop, replay S2..) | H14–H16, H19, H20, H22 |
| `request_cancelled` | control | cancel flag set | all in-flight work | same points as above; waiting items wake at once | 1 | `flush_cancel` → status `cancelled` | H17, H18, H22 |
| `stale_result` | control | an item finished, or a result reached S5, with an epoch that is no longer current (or the item was squashed) | that result | S4 after the agent returns (`_commit`); S5 guard | 1 | `discard` (never committed / dropped before synthesis) | H15, H17–H19, H22 |

### 1.5 Priority rules

1. **Control first.** Every stage entry checks the epoch/cancel flag before doing any work.
   Inside S4 the check runs before the data check, again while waiting (a stale item stops
   waiting for a producer *or* a resource), and again after the agent returns.
   *Shown by* H16 (an item waiting for `student_db` is amended: it never gets the resource,
   its new path runs and finishes while the holder still has the database) and H18 (a
   consumer waiting for its producer is cancelled: it never claims `student_db`).
2. **Data before structural.** A consumer claims its resources only *after* its operands are
   valid, so it never holds `student_db` while it stalls on a producer (that would turn one
   request's data hazard into another request's structural hazard).
3. **Structural last, oldest first.** Waiters are granted in `(seq, step)` order, not in
   thread order (H02: asked in order C, D, B; granted B, C, D).
4. Resources are always claimed in the fixed Project 15 order
   (`student_db → file_stats_tool → samples_store → routing_log`), so a stall can never become
   a circular wait.

### 1.6 Diagrams

| File | Shows |
|---|---|
| `diagrams/p16/hazard_detection_points.png` | where each check sits in S1..S5 and the commit point |
| `diagrams/p16/hazard_priority.png` | S4 issue logic for one work item: control → data → structural |
| `diagrams/p16/data_dependency.png` | the C1 dependency: latch (forward) vs committed slot |
| `diagrams/p16/structural_arbiter_sequence.png` | structural hazard H01 as a sequence |
| `diagrams/p16/control_redirect_sequence.png` | control hazard H15 (amend mid-S4) as a sequence |
| `diagrams/p16/request_states_p16.png` | status machine with `redirected` and `cancelled` |
| `diagrams/p16/hazard_timing_H*.png` | **measured** timing diagrams: stage bars + a bar from detection to resolution for every hazard |
| `diagrams/p16/data_forwarding_items.png` | **measured** work-item timeline, forwarding off (H07) vs on (H08) |
| `diagrams/p16/hazard_eval.png` | cost chart from `hazard-eval` |

---

## 2. Structural hazard resolution (Section 2)

`resources.py` replaces the Project 15 semaphores with an explicit arbiter (a condition
variable over a resource table):

- **Detect before access.** If `in_use == capacity`, or an older item is already waiting,
  a `resource_busy` event with the current holder is recorded *before* the item can touch
  the resource. H01 (final local run): detected at 32.7 ms, the holder released and the waiter
  was granted 12 ms later (44.9 ms).
- **Stall, oldest first.** The waiting list is ordered by `(seq, step)`; when the resource
  frees, the oldest waiter is granted (H02). This prevents starvation of an old request.
- **Schedule around.** Because S4 is multi-issue, a stalled item does not block its
  siblings: in H04 the code item of a combined request ran and committed while its database
  item waited (`committed:w1` before `granted:w0`). Results still go out in plan-step order.
- **No over-capacity, no leak.** `max_in_use` never exceeds capacity; resources are
  released in `finally`, also after a timeout (H05: the waiter gives up after 0.3 s with
  `timeout_release`, the request is `incomplete`, and the recovery check finds every
  resource free). `samples_store` has capacity 2, so two readers produce **no** hazard (H03).
- **Serialization.** `routing_log` keeps its single writer (S5), which now also claims it
  with priority `(seq, 99)`.

## 3. Data hazard resolution (Section 2)

The hazard unit keeps a **scoreboard** (`hazards.py`):

1. S4 registers every producer item of the request as `pending`.
2. A consumer whose producer is not `committed` records `raw_pending_producer` and stalls
   on the scoreboard (bounded by the producer's own timeout; a stale path ends the wait).
3. The producer **publishes** its result to an output latch when the agent returns, then
   **commits** it to the request's result slot after `writeback_ms` (SIMULATED commit time:
   validate, redact, store; 0 by default).
4. **Forwarding on** (default): the consumer reads the value from the latch the moment it is
   published (`stall_then_forward`). **Forwarding off**: it waits for the commit
   (`stall_until_commit`). With 60 ms write-back the consumer stalled 101 ms without
   forwarding and 41 ms with it; the request finished at 218 ms vs 158 ms
   (`diagrams/p16/data_forwarding_items.png`).
5. **Producer failed or timed out:** `kill_producer` releases every consumer at once, which
   records `producer_failed` and is squashed (`dependency_failed`); the database is never
   touched with an empty reference list (H09), and a timed-out producer cannot leave its
   consumer hanging (H10: request ends in ~0.3 s, `incomplete`).
6. On success, failure, flush or cancel, the request's scoreboard entries are removed
   (`clear_request`); the recovery check requires an empty scoreboard after every batch.

## 4. Control hazard and recovery handling (Section 3)

- **Unresolved route.** Ambiguous → `route_unresolved` / `no_dispatch`: nothing is issued
  on a guess (no work item exists, H11). Router exception → `decision_failed`, retried once
  after 20 ms (H12); if it fails again the request ends `error / decision_failed` and still
  nothing is dispatched (H13).
- **Amend = redirect.** `supervisor.amend()` bumps the path epoch. The next control check
  that sees an old-epoch record **flushes** the old path (squash unfinished items, drop old
  results, clear the scoreboard, count the wasted work), sets status `redirected`, cleans
  the new text with the Project 12 rules and **replays** S2 (and S3, S4 as needed) for the
  new epoch, with new work-item ids. Where the change is seen decides the cost:
  - before any work was issued (S3 entry, H14) → `reroute`, nothing to flush;
  - during S4 (H15) → the running item's result is `stale_result / discard` (never
    committed), then `flush_reroute`;
  - at S5 entry (H20) → S5 replays S2..S4 and then commits the new path.
  The replay runs inside the slot of the stage that saw the change (like a refetch that
  holds the slot): sending the record backwards through the bounded queues could deadlock
  against requests flowing forward.
- **Cancel.** `request_cancelled / flush_cancel`; the request ends with exactly one
  `cancelled` response and no partial result (H17, H18).
- **Stale results never reach synthesis.** Three guards: the S4 re-check after every agent
  call, the epoch of each `result_items` entry checked in S5 (H19 injects a stale result
  from the flushed path; S5 drops it), and the ledger refuses a late result of a squashed
  item (`stale_completion`).
- **Commit point.** S5 calls `begin_commit(epoch)`, which atomically checks the epoch and
  closes the request to amend/cancel. After it, an amend is refused as `amend_too_late` and
  the original answer stands (H21). So a response is never built from one path while the
  caller already switched to another.
- **Recovery check** (`hazards.check_invariants`, run after every batch and every `ask`):
  resources released · capacity never exceeded · scoreboard empty · every issued item ended
  exactly once (finished **or** squashed) · one response per request · no stale result in
  any answer · every hazard resolved. All 7 hold in all 22 scenarios.

Request status machine: `diagrams/p16/request_states_p16.png` (`supervisor.ALLOWED`).

---

## 5. Integrated demonstration and evaluation (Section 4)

### 5.1 Test matrix (`korra-pipe hazards`, `evidence/hazard_report.md`)

22 scenarios, each run 3 times; a scenario passes only if all of these hold:
**detected** (expected class/kind/resolution) · **before** (detection time ≤ the time of the
unsafe access or completion, from the signal log) · **never** (e.g. `committed:<stale item>`
never happened) · **correct** (answer equals the *reference*: the final text alone,
sequential, single-issue, no faults) · **recovered** (7 invariants) · **deterministic**
(identical hazard signature in every run).

| | Structural | Data | Control |
|---|---|---|---|
| Scenarios | H01–H05 | H06–H10 | H11–H21 |
| Integrated | H22: 15 overlapped requests (Project 15 workload + dependent, amended, cancelled, ambiguous, retried), every class at once, 14/14 non-cancelled answers equal their reference | | |

Result (local run): **22/22 passed**, 3 runs each. Determinism comes from fixed request ids
and **signal-triggered** actions ("amend when `granted:Q-H15/S4/w0:student_db` fires",
"hold the resource until `detected:structural:Q-H01B` fires"), not from sleeps; the matrix
was also run 5× twice with the same result. The Project 15 suite still passes (51/51,
coordination 10/10) and Project 14 37/37.

### 5.2 Cost of hazard management (`korra-pipe hazard-eval`, `evidence/hazard_eval.md`)

Mean of 3 runs, local run. `stage_ms` and `writeback_ms` are **simulated** service times
(labelled everywhere they are used).

**Structural** (10-request workload, overlapped, 50 ms/stage)

| policy | throughput req/s | mean latency ms | structural hazards | stall ms |
|---|---|---|---|---|
| `student_db` capacity 1 (default) | 13.2 | 459 | 4 | 62 |
| capacity 2 (what-if) | 13.6 | 449 | 1 | 5 |
| capacity 1, one S4 worker | 12.0 | 503 | 0 | 0 |

**Data** (6 identical requests, 40 ms process + 30 ms write-back)

| policy | throughput req/s | mean latency ms | data stall ms |
|---|---|---|---|
| dependent C1, single-issue (Project 15) | 11.4 | 341 | 0 (no hazard) |
| dependent C1, multi-issue, forwarding off | 11.4 | 342 | 426 |
| dependent C1, multi-issue, forwarding on | 13.6 | 287 | 248 |
| independent C2, single-issue (Project 15) | 11.3 | 344 | 0 |
| independent C2, multi-issue | 17.4 | 215 | 0 |

**Control** (one request, 30 ms/stage)

| event | latency ms | stages run | wasted work ms |
|---|---|---|---|
| no hazard | 160 | 5 | 0 |
| decision fails once → retry | 180 | 5 | 0 |
| amend during S2 → reroute | 191 | 6 | 31 |
| amend during S4 → flush + reroute | 269 | 7 | 104 |
| amend at S5 entry → flush + replay | 266 | 8 | 105 |
| cancel during S4 | 168 | 5 | 105 |

**Integrated** (20 ms/stage): clean 10-request workload 30.5 req/s, mean latency 200 ms;
H22 hazard-heavy batch (15 requests) 30.7 req/s, 230 ms; invariants hold in both.

### 5.3 What the numbers say (trade-offs)

- **Structural hazards cost waiting, not correctness.** The stall is the price of keeping
  one connection safe. A second connection removes most stalls but helps throughput only a
  little (13.2 → 13.6 req/s), because S4/S5 stage time, not the database, limits the rate.
  Removing overlap in S4 avoids hazards completely but loses throughput (12.0).
- **Multi-issue creates the data hazard, forwarding pays for it.** Without forwarding,
  multi-issue gives nothing for dependent requests (same as Project 15: the consumer must
  wait for the commit anyway). With forwarding the consumer skips the write-back wait:
  latency −16 %, throughput +19 %. For independent requests multi-issue is a clear gain
  (+54 % throughput) and has no data hazard at all.
- **Control hazards cost more the later they are resolved**, like a branch resolved late in
  a deep pipeline: an amend seen before S3 wastes one stage (31 ms), one seen in S4/S5
  throws away S2..S4 and replays them (~105 ms wasted, +68 % latency). Cancel is cheap for
  the pipeline (no replay). Retry adds the backoff (20 ms).
- **The hazard machinery is cheap when nothing happens.** The checks are counters and epoch
  comparisons; with no hazards the latency and throughput match Project 15.

## 6. Limits of the analogy

- **No clock, no fixed hazard window.** A CPU knows a RAW hazard exists for exactly k
  cycles; here stalls last as long as the producer's real work, so they are measured, not
  computed.
- **No speculation.** Korra never issues work on a *predicted* route (an LLM call is too
  costly to throw away often). The "branch" that resolves late is the caller changing the
  request; the flush/replay machinery is the same that speculation would need.
- **Redirect replays inside a slot** instead of refetching at the front of the pipeline, to
  avoid a backward edge in bounded queues (deadlock risk). This holds that slot longer.
- **Reads only.** All Korra data paths are read-only, so there is no WAR/WAW hazard on
  database rows; the only writes (result slots, routing log) are single-owner.
- **Forwarding saves simulated write-back time.** In this code the real commit step is
  sub-millisecond; `writeback_ms` stands in for validation/redaction/persistence that a
  real deployment would have, and is labelled as simulated.
