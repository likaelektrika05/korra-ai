# Korra: Multi-Agent Coordination (Project 17)

Lia Surguladze · COMPE 475, Fall 2026

Project 17 extends the validated Project 16 pipeline into coordinated **parallel execution
across multiple agents**. A job (several questions sent together) is decomposed by the
Project 14 router into a **task graph**; a **coordinator** schedules the independent tasks on
**N agent workers** at the same time, starts a dependent task only after its producer
committed, protects the shared services and the shared state, and **joins** the results into
one deterministic answer. Sequential and concurrent execution are measured and compared.

The full design, policies, results
and analysis are in **`COORDINATION.md`**.

## What was built (by rubric section)

| Section | What | Where |
|---|---|---|
| 1 Task graph and concurrency design | decomposition into `q<n>.s<k>` tasks, RAW edges, levels, rank, critical path, cycle check; shared-state and service-access rules; completion / cancellation / timeout / failure policy | `taskgraph.py`, `COORDINATION.md` §1, `diagrams/p17/task_graph.png`, `task_states.png` |
| 2 Parallel scheduling and agent execution | coordinator + N worker threads: only ready tasks, N credits, critical-path-first, task state + owner, retry, isolate / fail-fast, timeout, cancellation | `engine.py`, `diagrams/p17/coordinator.png`, logs `03`, `04` |
| 3 Synchronization and shared-state protection | message passing for task states, blackboard mutex, atomic commit point, order-independent reducer, global claim order, Project 16 arbiter + hazard unit | `blackboard.py`, `engine.py`, `diagrams/p17/commit_vs_timeout.png`, log `05` |
| 4 Aggregation and performance | join by task id + sha256 digest, explicit partial failure; strong + weak scaling, overhead, contention, LangGraph super-step comparison | `aggregate.py`, `evaluate.py`, `lg_backend.py`, `evidence/coord_eval.md`, logs `06`-`08` |

## Contents

```
Surguladze_Lia_Project17/
├── README.md
├── COORDINATION.md                 S1-S4 design, policies, measured results, analysis
├── HAZARDS.md, PIPELINE.md, ARCHITECTURE_P14.md   Project 16 / 15 / 14 specifications (base)
├── contracts/coord/                JSON Schemas: TaskSpec, TaskMessage, ResultMessage, TaskRecord,
│                                   CoordEvent, JobAggregate, task_states.json
├── diagrams/p17/                   task graph, coordinator, task states, commit vs timeout,
│                                   dataflow vs super-step (.mmd + .png); MEASURED Gantt charts,
│                                   strong_scaling.png, weak_scaling.png
├── diagrams/p14, p16, ...          earlier diagrams (base)
├── evidence/                       logs 01-11, coord_report.md (scenario matrix), coord_eval.md
│                                   (measurements), run_N4.json (full trace), routing_log.jsonl;
│                                   evidence/p16/ = the Project 16 evidence
├── tests/coord_jobs.json           the Project 17 workloads (+ Project 15/14 cases)
├── samples/, prompts/, schema.sql, docker-compose.yml, run_demo.ps1, RUN_ME.bat, .env.example
└── korra/
    ├── Dockerfile                  stage 1 builds + tests the C tool; stage 2 runtime (korra-coord)
    └── src/korra_coord/            NEW (Project 17)
        ├── taskgraph.py            S1  decompose, dependencies, levels, rank, critical path, cycle check
        ├── engine.py               S2/S3 coordinator, workers, policies, invariants, metrics
        ├── blackboard.py           S3  shared state: mutex, commit point, reducer, unsafe mode (tests)
        ├── aggregate.py            S4  deterministic join + digest
        ├── lg_backend.py           S4  the same tasks as a LangGraph StateGraph (fan-out / fan-in)
        ├── scenarios.py            M01-M20 scenario matrix
        ├── evaluate.py, charts.py  S4  measurements and charts
        └── cli.py                  plan, run, scenarios, evaluate, export-schemas, pipe (Project 16 CLI)
```
`korra_pipeline` (Projects 15/16), `korra_multipath` (14) and `korra_react` (12) are reused. The
only change to them: the Project 16 `HazardEvent` accepts the stage `coordinate` and the kind
`task_timeout`.

## Setup

Docker Desktop must be running. Create `.env` beside `docker-compose.yml` (never submitted):
```
copy .env.example .env
```
and set `POSTGRES_PASSWORD` (the OpenAI key is only needed for the Project 12 `pipe legacy ask`).

## Run

Full demonstration (build, task graph, parallel run, policies, synchronization, aggregation,
20-scenario matrix, measurements, Project 16 regression, database failure, routing log).
Logs go to `evidence\`, charts to `diagrams\p17\`:
```
powershell -ExecutionPolicy Bypass -File run_demo.ps1
```
(or double-click `RUN_ME.bat`; `RUN_REST.bat` re-runs everything after the build).

By hand:
```
docker compose build korra
docker compose up -d --wait db

docker compose run --rm korra plan                              # S1 task graph
docker compose run --rm korra run --workers 4                   # one coordinated job, full trace
docker compose run --rm korra run --workers 1 --no-trace        # sequential baseline
docker compose run --rm korra run --workers 3 --fault "q02.s0:hold_ms=700" --timeout 0.3
docker compose run --rm korra run --workers 2 --cancel-at "started:q04.s0"
docker compose run --rm korra run --workers 4 --backend langgraph
docker compose run --rm korra run --q "Who is enrolled in CS101?" --q "Analyze samples/clamp.c"
docker compose run --rm korra scenarios --repeat 3              # M01-M20
docker compose run --rm korra evaluate --repeat 3               # sequential vs concurrent
docker compose run --rm korra pipe hazards                      # Project 16 still works
docker compose down
```

Simulated times are labelled wherever they are used: `--sim-ms` is the agent "think" time
(stands in for a model call; no resource held), `--service-ms` the time a task holds its shared
resource (stands in for query / tool I/O). The real agent work (PostgreSQL, the C tool, the AST
parse) always runs.

## Results (Docker run, 2026-12-03, `run_demo.ps1`)

| Check | Result |
|---|---|
| Scenario matrix (`scenarios --repeat 3`) | **20/20 passed** |
| Invariants after every job | 10 checks: every task terminal once, commit at most once, no commit from a revoked attempt, only ready tasks ran, max running ≤ N, resources released, credits returned, no lost update, every hazard resolved, no illegal transition |
| Deterministic aggregate | one digest for inline, N = 1, 2, 4, 8, 3 shuffled completion orders and LangGraph (7 different completion orders seen) |
| Speedup, agent-like tasks | N=2 1.94×, N=4 **2.97×**, N=8 **3.95×** (bounds: work/student_db 5.13, work/span 7.02) |
| Speedup, database-heavy | N=8 **1.81×** (bound from the serial `student_db`: 1.96) |
| Real work only | N=8 1.85× (bound 2.03); in the local run, with ≈4 ms tasks, N=8 was slower (0.91×) |
| LangGraph super-steps vs dataflow | 7-13 % slower at N = 4-8 (barrier; same digest) |
| Weak scaling | efficiency 1.00 / 0.86 / 0.64 / 0.45 at N = 1 / 2 / 4 / 8 |
| Real failure (database stopped) | database tasks time out, code tasks finish, job `partial` with reasons |
| Regression | Project 16 hazard matrix 22/22, Project 15 51/51 + coordination 10/10, Project 14 37/37, C tool tests, secret scan passed |

## Screenshots (`evidence/screenshots/`, from the Docker run)

| File | Shows |
|---|---|
| `01_docker_build.png`, `02_db_healthy_contracts.png` | build starts; image built, database healthy, schemas exported |
| `03_task_graph_plan.png`, `04_scenarios_M01_M02.png` | S1: questions → tasks, critical path; graph checks |
| `05_parallel_trace_N4.png`, `06_sequential_N1.png`, `07_scenarios_M03_M06.png` | S2: 4 tasks start together; N=1 baseline; scheduling checks |
| `08_timeout_trace.png`, `09_cancel_trace.png`, `10_scenarios_M07_M11.png` | S2: timeout, cancellation, failure / retry policies |
| `11_scenarios_M12_M15.png`, `12_race_unsafe.png`, `13_race_locked.png` | S3: race, duplicates, reducer, contention; unsafe vs locked run |
| `14_scenarios_M19_M20.png`, `15_langgraph_run.png` | S4: one digest everywhere; partial failure; LangGraph backend |
| `16_matrix_20_of_20.png`, `17_evaluate.png` | full matrix 20/20; sequential vs concurrent measurements |
| `18_regression_p16_hazards.png`, `19_regression_p15_p14.png` | Project 16 hazards and earlier projects still pass |

## Security

- No key or password in the image (`.env` is in `.dockerignore`; credentials come from `env_file`).
- The database is only read. Trace, hazard events and the routing log hold ids, states, kinds
  and short notes only; answers and log lines pass through Project 12 `guards.redact`. The
  secret scan runs on `evidence/`.
- Faults (`--fault`, `--cancel-at`, `--unsafe`) are command-line test options only; they are
  never reachable from question text.
