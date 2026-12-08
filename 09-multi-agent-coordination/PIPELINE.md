# Korra Request Pipeline (Project 15)

Lia Surguladze · COMPE 475, Fall 2026

It builds on the Project 14 agents (Decision/Routing,
Database Search, Code Analysis), which are reused unchanged through their shared contract
(`ARCHITECTURE_P14.md`). Project 16 will add explicit hazard detection on top of these
stage contracts.

Code: `korra/src/korra_pipeline/` · Schemas: `contracts/pipeline/` · Diagrams: `diagrams/`

## 1. Stages and ordering

Every request passes through five stages, always in this order:

| # | Stage | One job | Reused component | CPU analogy |
|---|---|---|---|---|
| S1 | **intake** | validate caller + request, normalize text, start the trace | P12 `build_context`, `clean_user_request` | IF (fetch) |
| S2 | **classify** | choose the path(s): `database`, `code`, `combined`, or reject (`unsupported`, `ambiguous`) | P14 Decision/Routing agent | ID (decode) |
| S3 | **dispatch** | supervisor issues one work item per plan step, declares the resources each will claim | `Supervisor.issue()` | issue |
| S4 | **process** | run the work items through the agents while holding the claimed resources; dependent items read the earlier result | P14 Database Search + Code Analysis agents, `ResourceManager` | EX / MEM |
| S5 | **synthesize** | combine results in plan-step order into the one final response; write the routing log | P14 `compose_answer()` | WB |

Diagrams: `diagrams/pipeline_flow.png` (stages, queues, resources),
`diagrams/request_states.png` (status machine), `diagrams/stage_contracts.png` (records),
`diagrams/pipeline_timing_simulated.png` and `pipeline_timing_real.png` (measured timing).

## 2. Identifiers

| Identifier | Format | Example | Set by |
|---|---|---|---|
| request id | `Q-<seq 3 digits>-<8 hex>` | `Q-003-1a2b3c4d` | supervisor at admission |
| sequence number `seq` | integer, admission order | `3` | supervisor (key of the in-order output buffer) |
| stage instance id | `<request id>/S<n>` | `Q-003-1a2b3c4d/S4` | supervisor, one per stage per request |
| work item id | `<request id>/S4/w<step>` | `Q-003-1a2b3c4d/S4/w1` | S3 dispatch, once only |
| stage names | `intake`, `classify`, `dispatch`, `process`, `synthesize` (S1..S5) | | fixed (`STAGES`) |

## 3. Stage contracts (inputs, outputs, errors)

Each record **extends** the previous one, so later stages can still see the identity and the
earlier decisions (like pipeline registers carrying an instruction's fields forward). Every
stage validates its input with pydantic before doing any work; `extra` fields are forbidden.

**Common envelope** (every record): `request_id`, `seq ≥ 0`, `caller` (`CallerContext`),
`failed_stage` (`StageFailure` or null), `rejected` (bool).

| Stage | Input | Output | Errors it can produce |
|---|---|---|---|
| S1 intake | raw `{context, text}` | `IntakeRecord` + `text`, `request_preview` (redacted, ≤ 120 chars) | `invalid_context` (bad role, student without email), `invalid_input` (empty / too long): **rejected**, not failed |
| S2 classify | `IntakeRecord` | `ClassifyRecord` + `decision` (`RouteDecision`: route, rule, operands, plan) | `unsupported` / `ambiguous` → **rejected** with the router's reason code; router error → failed |
| S3 dispatch | `ClassifyRecord` | `DispatchRecord` + `work_items[]` (`WorkItem`: id, `AgentRequest`, `resources[]`, `depends_on_item`) | `duplicate_dispatch` (same work item issued twice) |
| S4 process | `DispatchRecord` | `ProcessRecord` + `results[]` (`AgentResult`, plan-step order), `resource_waits[]` | agent errors stay **step** results (`tool_failure`, `not_found`, `privacy`, …, `dependency_failed`); `stage_timeout` (item or resource wait too long) → failed, **incomplete** |
| S5 synthesize | `ProcessRecord` | `PipelineResponse` (the P14 `MultiPathResponse` fields + `seq` + `pipeline` trace) | never fails silently: a crash here still yields an `error` response |

Errors that any stage can produce: `invalid_stage_input` (the incoming record broke the
contract), `stage_failure` (unexpected exception, caught at the stage boundary: only the
exception type and a short message are kept, never a stack trace or secret).

**Error flow.** No exception crosses a stage boundary. A failed or rejected record still
moves forward; S2–S4 see `failed_stage`/`rejected` and do no work (their trace row says
`skipped`, a *bubble*). S5 always runs, so **every admitted request ends with exactly one
`PipelineResponse`**.

**Final status** (`PipelineResponse.status`), decided only in S5:

| Condition | Status | `reason_code` |
|---|---|---|
| S1 rejected the input | `error` | `invalid_context` / `invalid_input` |
| S2 unsupported | `refused` | router code (`write_not_permitted`, `prompt_injection`, …) |
| S2 ambiguous | `needs_clarification` | `missing_detail` |
| a stage failed | `error` | `stage_failure` / `invalid_stage_input` / `duplicate_dispatch` |
| a work item timed out | `incomplete` (finished steps are still reported) | `stage_timeout` |
| admission queue full, policy `reject` | `error` | `pipeline_busy` |
| otherwise | P14 rules: `answered` / `refused` (privacy) / `error` (agent error) | |

## 4. Request status (explicit, supervisor-owned)

`received → validated → classified → dispatched → processed → completed`, plus `rejected` and
`failed`, which also end in `completed` once S5 has written the response. Only the edges in
`supervisor.ALLOWED` are possible; anything else (for example `received → completed`) raises
`illegal_transition`. The full history is part of every response
(`pipeline.status_history`). Each stage instance also has its own status:
`done`, `skipped` (bubble), `failed`.

## 5. Completion rules

- A **stage** is complete when it has returned its output record (or a failure record).
- A **work item** is complete when its `AgentResult` is stored, exactly once
  (`finish_item`); a second result for the same item is refused (`duplicate_completion`).
- A **request** is complete when S5 has called `supervisor.complete()`. That call is
  write-once: a second final response for the same request is refused and the first is kept.
  **S5 is the only stage that writes a final result** (deterministic ownership).
- **Output** leaves in admission order: the supervisor holds a finished response until every
  earlier `seq` has finished (in-order output buffer, like in-order commit).

## 6. Dependencies and shared resources

**Data dependency inside a request.** For the dependent combined route (rule C1),
`w1 = database.verify_references` depends on `w0 = code.extract_references`. S4 runs `w1` only
after `w0` has a result, and passes `w0`'s `course_codes`/`emails` as `w1`'s input. If `w0`
did not succeed, `w1` is not run and records `dependency_failed`. Independent combined
requests (C2) run their two items in plan order without passing data.

**Shared resources** (declared by S3 for each work item, claimed by S4):

| Resource | Capacity | Claimed by | Why limited |
|---|---|---|---|
| `student_db` | 1 | every database work item | one connection slot to PostgreSQL |
| `file_stats_tool` | 1 | `file_statistics`, `analyze_file` | one copy of the Project 07 C binary |
| `samples_store` | 2 | code items that read a file | read-only folder, two readers at once |
| `routing_log` | 1 | S5 (append one line) | one writer, or lines would interleave |

**Coordination policy** (`resources.py`): a work item claims all its resources before it
runs, in the fixed order `student_db → file_stats_tool → samples_store → routing_log` (same
order for everyone, so no circular wait and no deadlock). A busy resource makes the item
**wait** (stall); the wait, the resource and the current holder are recorded as a
`ResourceWait`. A wait longer than the timeout (default 10 s) fails the item with
`stage_timeout`. Resources are released in `finally`, even when the agent fails. The demo
shows `student_db` never has more than one user (`max_in_use = 1`) while conflicts happen.

These are **structural conflicts** (two overlapped requests need the same capability).
Project 16 will add explicit detection and handling for structural, data and control hazards.

## 7. Queues, waiting and backpressure (overlapped mode)

| Queue | Between | Capacity | When full |
|---|---|---|---|
| `q_in` | admission → S1 | 4 | policy `block`: the feeder waits; policy `reject`: `pipeline_busy` |
| `q12`, `q23`, `q34`, `q45` | S1→S2, S2→S3, S3→S4, S4→S5 | 2 each | the upstream stage **stalls** until there is room |

One worker thread per stage, except S4, which has two workers (two requests can be in
process at once, so they can conflict on resources). S5 is a single worker so the final
result has one owner. A stall is written into that stage's trace row
(`stalled N ms: next queue full`). Nothing is dropped: in the backpressure test, 8 requests
through a queue of capacity 1 with a slow S4 cause 12 stalls and all 8 are answered.

## 8. Sequential vs overlapped (Docker run; full numbers in `evidence/throughput_report.md`)

Same 10-request workload (`tests/workload.json`), same code, measured in Docker:

| Stage time | Mode | Makespan | Throughput | Mean latency |
|---|---|---|---|---|
| 50 ms simulated per stage + real work | sequential | 2885 ms | 3.47 req/s | 288 ms |
| | overlapped | 853 ms | 11.73 req/s | 534 ms |
| real work only | sequential | 211 ms | 47.4 req/s | 21 ms |
| | overlapped | 173 ms | 57.85 req/s | 99 ms |

- **Throughput improves, latency does not.** With balanced stages, overlap gives 3.38×
  throughput (ideal from the measured stage times: `n·Σt / (Σt + (n−1)·max t)` = 2.81×; two S4
  workers let it beat the one-worker estimate), but each request takes **longer** (1.85×) because it waits in queues and for `student_db`.
- **The slowest stage sets the rate.** With real work only, S4 (database round trips) is
  almost all of the time, so overlap gives only 1.22× (formula: 1.33×). Pipelining
  helps only when the work is spread over stages of similar length.
- **S5 becomes the next bottleneck** in the overlapped chart: S4 has two workers but S5 has
  one (the single owner of the final result), so requests wait in `q45`.
- Answers are identical in both modes (test C10).

The 50 ms "simulated service time" stands in for work that a real deployment would have in
each stage (for example a model call in S2). It is labelled everywhere it is used.

## 9. Limits of the pipeline analogy

- **Stages are not clocked.** A CPU pipeline advances every stage on the same clock edge;
  here each stage takes as long as its work, so stalls come from uneven stage times and
  queue capacity, not from a global clock.
- **Requests are independent.** CPU instructions share registers, so data hazards are
  common; Korra requests only share resources (DB, tool, log). The only data dependency is
  inside one request (C1), and it is handled by running the dependent item after its producer.
- **No speculation, no flush.** S2 decides the route before any work is issued, so there is
  no wrong-path work to discard. Control hazards are left to Project 16.
- **Out-of-order inside, in-order outside.** Two S4 workers can finish out of order; the
  supervisor's output buffer restores admission order, like a reorder buffer at commit.
- **Threads, not hardware.** Python threads share one interpreter; overlap helps because
  stages wait on I/O (database, C tool, simulated service time), not because they compute in
  parallel.
