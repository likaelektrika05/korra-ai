# Korra Multi-Agent Coordination (Project 17)

Lia Surguladze · COMPE 475, Fall 2026

1 shared-memory synchronization,
18.3 message passing and partial failure, 18.5 multiprocessor performance, 18.6 multi-agent
coordination). It builds on the validated Project 16 pipeline: the Project 14 agents, the
Project 15 contracts and the Project 16 hazard unit and arbiter are reused unchanged.

Code: `korra/src/korra_coord/` · Schemas: `contracts/coord/` · Diagrams: `diagrams/p17/` ·
Evidence: `evidence/` (logs `01`-`11`, `coord_report.md`, `coord_eval.md`)

## 0. What changes from Project 16

| | Project 16 | Project 17 |
|---|---|---|
| Unit of work | one request (1-2 agent steps) through 5 stages | a **job**: many questions at once, decoded into an agent **task graph** |
| Parallelism | pipeline overlap (one worker per stage, 2 in S4) | **N agent workers** run independent tasks at the same time (MIMD, task-level parallelism) |
| Scheduling | FIFO queues between stages | **list scheduler**: only ready tasks, at most N running, critical path first |
| Data dependency | scoreboard + forwarding inside one request | the same RAW rule as a **graph edge**: a consumer is ready only when its producer **committed** |
| Shared state | per-request records | one **blackboard** per job: mutex, atomic commit point, order-independent reducer |
| Failure | per request (error / incomplete) | per task: **isolate** (skip dependents only) or **fail-fast**, retry, timeout, cancel |
| Result | one response per request, in admission order | one **joined aggregate** per job, identical for every N, backend and completion order (sha256 digest) |
| Hazard controls | structural / data / control | kept: the same arbiter and hazard unit run inside every job (section 3.6) |

## 1. Task graph and concurrency design (Section 1)

### 1.1 Decomposition

A job is a list of questions sent together, for example an instructor's course audit
(`tests/coord_jobs.json`, job `standard`, 12 questions). Each question is decoded by the
Project 14 Decision/Routing agent. **Every plan step becomes one task** with a fixed id
`q<question>.s<step>`, so the same job always has the same ids:

| Question | Route (rule) | Tasks |
|---|---|---|
| q00 Who is enrolled in COMPE475? | database (D1) | q00.s0 `course_roster` |
| q01 Analyze samples/grade_calc.py | code (K1) | q01.s0 `analyze_file` |
| q02 Check whether the codes/emails in enrollment_check.py exist | combined, **dependent** (C1) | q02.s0 `extract_references` → q02.s1 `verify_references` |
| q03, q10 File statistics / analyze a file | code (K1) | q03.s0, q10.s0 |
| q04, q05, q06, q09, q11 courses, rosters, students | database (D1) | one task each |
| q07 Find student Carol | **ambiguous** (A1) | none: asks for clarification, nothing issued on a guess |
| q08 Count lines in notes.txt and list courses | combined, **independent** (C2) | q08.s0 and q08.s1 (no edge) |

Result: **13 agent tasks**, 12 ready at the start, 1 data edge, 77 independent task pairs.
Diagram: `diagrams/p17/task_graph.png` (also `task_graph.mmd` and LangGraph's own rendering
`langgraph_fanout.png`). Command: `korra-coord plan` (log `02_task_graph.log`).

### 1.2 Dependencies

| Kind | Edge | Rule |
|---|---|---|
| **Data (RAW)** | q02.s0 → q02.s1 | the consumer's operands (`course_codes`, `emails`) are the producer's result. It becomes ready only when the producer has **committed**, and the operands are copied from the committed value (forwarding). If the producer did not return a value, the consumer is **skipped** (`dependency_failed`) |
| **Resource** | none | two tasks that both need `student_db` are *independent*: either order is correct. The arbiter serializes them at run time (a structural conflict, not an edge) |
| **Join** | every task → join | the aggregation runs once, after every task is terminal (barrier) |

The graph is checked before anything runs: Kahn's algorithm must order every task, so a
dependency **cycle** (a deadlock built into the plan) or an edge to an unknown task is refused
(`cycle_detected`, `missing_dependency`, scenario M02).

For scheduling each task gets a **level** (longest chain of producers above it) and a **rank**
(bottom level: estimated time of the longest path from the task to the join). The critical path
is q02.s0 → q02.s1. Measured in Docker, work/span = 1674 / 238 ms, so **no number of workers can
be faster than 7.0×** on this job.

### 1.3 Shared state and service-access rules

| Shared thing | Who uses it | Capacity / owner | Protection |
|---|---|---|---|
| task table (state, owner, attempt, times) | coordinator | **one writer**: the coordinator thread | ownership + message passing: workers never write it, they send messages |
| `student_db` | every database task | capacity 1 | Project 16 arbiter: claim before use, stall oldest-first |
| `file_stats_tool` | file_statistics, analyze_file | capacity 1 | arbiter |
| `samples_store` | code tasks that read a file | capacity 2 | arbiter |
| `routing_log` | the join (one line per job) | capacity 1 | arbiter |
| blackboard: facts + counters | every task that commits | shared memory | **mutex** + atomic commit point + reducer |
| final aggregate | the join | **one owner** (the join) | written once, after the barrier |

Claim rules (unchanged from Projects 15/16): a task claims **all** its resources before it
works, always in the global order `student_db → file_stats_tool → samples_store → routing_log`,
and releases them in `finally`. Lock hierarchy: resources first, released, *then* the
blackboard lock (a leaf lock, never held while waiting for anything).

### 1.4 Synchronization points and result ownership

1. **Ready** (producer → consumer): consumer waits for the producer's commit.
2. **Credit** (bound N): a task waits for a free worker.
3. **Resource grant**: a task waits for its shared service (arbiter).
4. **Commit point** (blackboard mutex): one commit at a time; commit vs timeout decided here.
5. **Join barrier**: the aggregate waits for every task.

Result ownership: a task's result belongs to the attempt that committed it (write-once). A
question's answer and the job aggregate belong to the join only.

### 1.5 Completion, cancellation, timeout and failure

| Event | Policy | What happens |
|---|---|---|
| completion | | a task is complete when its attempt **commits** (atomic, once). A second result for the same dispatch is refused (`duplicate_rejected`) |
| agent error, transient (`tool_failure`) | retry | back to `ready`, retried after 10 ms with a new attempt token (default 1 retry) |
| agent error, permanent | **isolate** (default) | task `failed`; its dependents `skipped` (dependency_failed); every unrelated branch continues; job `partial` |
| | **fail_fast** | the whole job is cancelled at the first failure |
| timeout (default 10 s per task) | revoke | task `timed_out` at its deadline, dependents skipped **at once**. The worker's late result is refused at the commit point. Its credit comes back only when the worker really stops |
| job cancellation | flush | pending/ready → `cancelled`; running tasks are revoked: a worker that is thinking or waiting for a resource stops at once (cooperative); nothing commits after the cancel |
| resource wait too long | fail | task `failed` (`resource_timeout`) |

Task states and legal transitions: `diagrams/p17/task_states.png` (`contracts.ALLOWED`;
anything else raises `illegal_transition`).

## 2. Parallel scheduling and agent execution (Section 2)

`engine.py` (diagram `diagrams/p17/coordinator.png`):

```
coordinator loop (1 thread)                       worker Wi (N threads)
  make roots ready                                  take TaskMessage from work_q
  while some task not terminal:                     send "started"
    dispatch: while free credit and ready task:     1 THINK  (simulated agent time, no resource,
      pop largest rank -> running, attempt+1,               wakes at once if revoked)
      new token, operands from committed producer   2 CLAIM resources (P16 arbiter, oldest first)
      send TaskMessage                                 call the Project 14 agent
    wait for a message or the next deadline         3 RELEASE resources, then COMMIT (blackboard)
    started -> record owner, start time             send ResultMessage
    result  -> credit back; commit/retry/fail;
               release consumers (ready or skipped)
    deadlines -> revoke + timed_out
  join -> aggregate -> routing log line
```

- **Only ready tasks**: a task enters the ready queue only from `_release_consumers`, after its
  producers committed. Checked after every run (`only_ready_tasks_ran`).
- **Bounded concurrency**: N credits. Checked from the measured start/end of every attempt
  (`concurrency_bound`): never more than N tasks run at once, also during a timeout.
- **Priority**: largest rank first, then task id (critical-path-first list scheduling), so
  q02.s0 starts first and its consumer is not left for the end (M05).
- **State and ownership**: every row has one state, the owner worker, attempt, ready / dispatch /
  start / claim / release / finish / commit times. `korra-coord run` prints the full
  coordination trace and the task table (log `03_parallel_run.log`).

Three backends run the same tasks through the same `execute()`: `dataflow` (this
coordinator), `inline` (same rules, one thread, no queues: the sequential program), and
`langgraph` (section 4.4).

Evidence: M03-M11 in `evidence/coord_report.md`, 3 runs each, all pass. Examples
(`04_policies.log`): with q02.s0's tool hung for 700 ms and a 0.3 s timeout, q02.s0 is
`timed_out` and q02.s1 `skipped` at 302 ms, the other 11 tasks succeed, and the late result
arrives at 757 ms and is refused. Cancelled when q04.s0 starts, q04.s0 stops while thinking,
5 queued tasks never start, nothing commits afterwards. With the database stopped
(`10_database_down.log`) each connection attempt hangs while holding `student_db`, so the
database tasks queue behind it and time out at 10 s; every code task still finishes, and the
aggregate says which answers are incomplete and why (job `partial`).

## 3. Synchronization and shared-state protection (Section 3)

### 3.1 Strategy per shared thing

| Strategy | Used for | Why this one |
|---|---|---|
| **ownership + message passing** | task states | one writer, no lock needed; workers report through `inbox`, like nodes of a cluster sending messages (18.3) |
| **lock (mutex)** | blackboard facts and counters | many writers, short critical section (18.1) |
| **arbiter (counting semaphore + oldest-first queue)** | DB, C tool, samples, log | capacity-limited services; Project 16 code reused |
| **write-once tokens** | commit vs timeout/cancel, duplicate messages | makes "complete exactly once" a property of the data, not of timing |
| **reducer** | conflicting facts from different agents | the final value must not depend on arrival order (18.6) |

### 3.2 Races and lost updates

A counter update is a read-modify-write. Without the lock (`--unsafe`, tests only) two
workers can read the same old value and one update is lost. Scenario M12: 8 threads × 25
increments give **25 instead of 200** without the lock and exactly 200 with it. On a real job
with 8 workers the `no_lost_update` invariant catches the race (`05_sync.log`:
`BAD no_lost_update: lost {'tasks_committed': 2}`; the number changes from run to run) and the
digest changes. With the lock nothing is lost.

### 3.3 Atomic commit point (no duplicate completion, no stale write)

`try_commit()` and `revoke()` both run under the blackboard mutex
(`diagrams/p17/commit_vs_timeout.png`). For each attempt exactly one wins: a result can never
be committed after its task timed out or was cancelled, and never twice (M10, M11, M13).

### 3.4 Conflicting updates: the reducer

Different agents report the same fact: the code agent sees `EE330` in a file (exists:
unknown), the verifying database task says it does not exist. Rule: **higher source rank wins**
(verified database 3 > database 2 > code 1), equal rank → **smaller task id** wins; list fields
are merged as a sorted union. The rule is commutative and associative: all 24 orders of 4
conflicting updates give the same state, and real jobs with shuffled completion order give the
same shared state (M14; 7 conflicts resolved per standard job).

### 3.5 Deadlock, starvation, stale reads

- **Deadlock** needs a circular wait. M16 shows it: two threads taking two locks in opposite
  order are both stuck after 250 ms and only recover by timing out. In Korra the same two
  resources requested in opposite order both finish, because claims are sorted into one global
  order, and the blackboard lock is a leaf (released resources first; checked on every task).
  The task graph itself cannot deadlock: cycles are refused before execution.
- **Starvation** is different: a task that could run but is always passed over. The arbiter
  grants the oldest dispatch first, and ready tasks are picked by a fixed priority, so every
  waiting task is eventually served.
- **Stale reads**: a consumer reads only a *committed* producer value, copied at dispatch
  (M17), and blackboard snapshots are taken under the lock with a version number (never torn).

### 3.6 Project 16 hazard controls preserved

| Project 16 class | In Project 17 | Resolution | Evidence |
|---|---|---|---|
| structural | two tasks want `student_db` / the C tool | `resource_busy` detected **before** the grant, stall oldest-first (same arbiter) | M15: 8 uses, 7 conflicts, `max_in_use = 1` |
| data | consumer before producer | `raw_pending_producer` → `forward` from the committed result; producer failed → `squash_consumer` | M17, M07 |
| control | timeout, cancel, late result | `task_timeout` → `timeout_release`, `request_cancelled` → `flush_cancel`, `stale_result` → `discard` | M10, M11, M18 |

Every hazard is resolved in every run (`every_hazard_resolved`), and the Project 16 matrix
still passes **22/22** (`09_regression.log`), with Project 15 (51/51), Project 14 (37/37),
the C tool tests and the secret scan.

## 4. Result aggregation and performance evaluation (Section 4)

### 4.1 Deterministic aggregation

The join reads results **by task id**, never by arrival order: questions in index order,
steps in plan order, each answer composed by the Project 14 `compose_answer()`. The shared state
comes from the reducer, keys sorted. Timing values are excluded. The sha256 digest of the
canonical JSON is the proof: inline, dataflow N = 1, 2, 4, 8, three shuffled completion orders
and LangGraph all give **`b2a3db2a…`** although 7 different completion orders were observed
(M19; `coord_eval.md` shows one digest in every row).

Partial failure and timeout are explicit (M20): the job is `partial`, each affected question
is `incomplete` with the reason ("q02.s0 timed_out (task_timeout); q02.s1 skipped
(dependency_failed)", "q12.s0 failed (syntax_error)"), every other question is answered,
and the digest is still the same with N=4 and N=2 + shuffled order.

### 4.2 Measurements (`evidence/coord_eval.md`, median of 3, Docker run)

Speedup S = T(N=1) / T(N), efficiency E = S/N, Karp-Flatt serial fraction
e = (1/S − 1/N)/(1 − 1/N). Simulated times are labelled; the real agent work (PostgreSQL, C tool,
AST) is always included.

| Profile | N=1 | N=2 | N=4 | N=8 | Bound from N=1 run |
|---|---|---|---|---|---|
| agent (80 ms simulated think) | 1686 ms | 870 ms, S 1.94, E .97 | 568 ms, **S 2.97**, E .74 | 426 ms, **S 3.95**, E .49 | work/student_db 5.13, work/span 7.02 |
| contended (DB held 40 ms) | 1090 ms | 776 ms, S 1.41 | 629 ms, S 1.73 | 601 ms, **S 1.81** | work/student_db **1.96** |
| real work only | 358 ms | 318 ms, S 1.13 | 280 ms, S 1.28 | 193 ms, **S 1.85** | work/student_db 2.03 |
| LangGraph (agent) | 1583 ms | 865 ms, S 1.95 | 609 ms, S 2.77 | 480 ms, S 3.51 | 1.13× slower than dataflow at N=8 |

Weak scaling (4 tasks per worker, agent profile): efficiency 1.00, 0.86, 0.64, **0.45** at N = 1,
2, 4, 8, while the total `student_db` wait grows from 0 to 3.6 s. Charts: `strong_scaling.png`,
`weak_scaling.png`, Gantt charts `gantt_dataflow_N1/N4.png`, `gantt_contended_N4.png`,
`gantt_langgraph_N4.png`.

### 4.3 Analysis: when parallel execution helps and when coordination dominates

- **It helps when tasks are long and independent.** With agent-like tasks (a model call of
  ~80 ms) 2 workers give 1.94× (almost ideal), 4 give 2.97× and 8 give 3.95×.
- **Serial limit (Amdahl).** `student_db` has capacity 1, so every database query is serial no
  matter how many workers there are. In Docker a query holds it for ~25 ms (a new connection
  over the container network), so even the agent profile is capped at work/student_db = 5.13,
  tighter than the critical path. In the contended profile `student_db` is held 550 of 1078 ms of
  work, so S ≤ 1.96; measured 1.81 at N=8. Its Karp-Flatt fraction stays ≈ 0.42-0.49 as N grows:
  the limit is real serial work, not overhead. More workers only add waiting (1.9 s of total wait
  at N=8) and utilization drops to 0.63.
- **Contention grows with N.** In the agent profile the Karp-Flatt fraction rises 0.03 → 0.12 →
  0.15 and resource wait rises 28 → 356 → 890 ms: workers are "busy" but waiting for the shared
  database. That is why efficiency falls to 0.49 at N=8.
- **Critical path (span).** Even with unlimited workers the job cannot finish before
  q02.s0 → q02.s1 (238 ms): work/span = 7.0.
- **Imbalance.** 13 tasks do not divide evenly over 8 workers, and the last tasks are database
  tasks queued on `student_db`.
- **Overhead and the communication-to-computation ratio.** One coordinator round (message,
  credit, commit) is about 1 ms per task (dataflow N=1 minus inline, agent profile); in the other
  profiles the difference is within run-to-run noise. That is small next to an 80 ms task. When a
  task is tiny, coordination dominates: in the local run (no Docker network, ≈4 ms per task)
  N=8 was *slower* than N=1 (0.91×). In Docker the "real work" tasks are longer (≈27 ms, mostly
  waiting on the network database), so threads still help, up to the `student_db` bound
  (1.85× of 2.03). Parallel execution pays off only when each task works much longer than it
  communicates and waits.
- **Barrier vs dataflow.** LangGraph runs in super-steps: q02.s1 can only start after *all* of
  step 1 has finished (about 480 ms in `gantt_langgraph_N4.png`, versus about 193 ms in
  `gantt_dataflow_N4.png`, and one LangGraph slot sits idle before it), and nodes are not taken by
  critical path. That costs 7-13 % at N = 4-8. At N=1 LangGraph was 6 % faster: with nothing to
  overlap, it saves the coordinator's messages and credits.
- **Weak scaling.** When the job grows with N, efficiency falls to 0.45 at N=8 because every
  extra worker adds database queries to the same single `student_db` (3.6 s of waiting): a
  shared resource that does not grow with the workers, like a shared bus or memory port.
- **Threads, not cores.** The workers are Python threads. They overlap because agent work
  waits on I/O (PostgreSQL, the C tool subprocess, the simulated model call), which releases the
  interpreter lock. CPU-bound work in Python (the AST parse) would not speed up: real
  multiprocessing would need processes, which would make the shared blackboard a message-passing
  service (more communication cost).

## 5. Connection to Module 18

| Module 18 idea | In Korra |
|---|---|
| 18.1 race, lock, critical section, barrier, deadlock vs starvation | blackboard mutex (M12), join barrier, global claim order (M16), oldest-first grants |
| 18.1 coherence / consistency | one commit at a time with a version number: every reader sees commits in one order |
| 18.3 message passing, partial failure | TaskMessage / ResultMessage with ownership; failure isolation, timeouts, late messages refused |
| 18.4 interconnect contention | `work_q` / `inbox` and `student_db` are shared paths: contention measured as wait time |
| 18.5 speedup, efficiency, strong vs weak scaling, serial limits | section 4 (Karp-Flatt, work/span, work/serial-resource bounds) |
| 18.6 schedule, synchronize, protect, aggregate, reducer, evidence | sections 1-4, coordination trace, digest |

## 6. Limits

- Timeouts revoke a task but cannot kill a hung, non-cooperative tool: its worker and any
  resource it holds stay busy until it returns (the credit is returned only then, so the
  concurrency bound stays true). A hung tool can make other tasks wait for its resource.
- The LangGraph backend does not implement per-task timeouts, retries or cancellation; it is
  used to compare the scheduling model and to confirm the same digest.
- The simulated think and hold times stand in for model calls and query time; they are
  labelled wherever they are used. The numbers are from the Docker run (`run_demo.ps1`,
  Docker Desktop on Windows, 2026-12-03); timings change a little from run to run.
