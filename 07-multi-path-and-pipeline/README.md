# Korra: Request Pipeline Implementation (Project 15)

Lia Surguladze · COMPE 475, Fall 2026

Korra's Project 14 agents (Decision/Routing, Database Search, Code Analysis) now run inside a
**five-stage request pipeline**: **intake → classify → dispatch → process → synthesize**.
A supervisor gives every request an id, tracks its status, issues each unit of agent work
exactly once, and owns the single final response. Shared tools and storage (the student
database, the C `file_stats` tool, `samples/`, the routing log) are coordinated so
overlapped requests never use them at the same time. The pipeline runs in a **sequential**
mode and an **overlapped** mode, and the two are measured against each other.

The full specification is **`PIPELINE.md`**.

## Contents

```
Surguladze_Lia_Project15/
├── README.md
├── PIPELINE.md                  S1: stages, ids, contracts, errors, status, completion, resources, queues, analogy limits
├── ARCHITECTURE_P14.md          Project 14 agents and shared contract (reused unchanged)
├── contracts/pipeline/          S1: JSON Schemas of every interstage record (IntakeRecord ... PipelineResponse)
├── contracts/*.schema.json      Project 14 agent contract (AgentRequest, AgentResult, ...)
├── diagrams/                    S1/S4: pipeline_flow, request_states, stage_contracts (.mmd + .png),
│                                pipeline_timing_simulated.png + pipeline_timing_real.png (measured), p14/
├── tests/pipeline_cases.json    S4: 22 pipeline cases (stages, failures, coordination)
├── tests/multipath_cases.json   Project 14 cases, re-run through the pipeline (routing accuracy)
├── tests/workload.json          10-request workload for the sequential vs overlapped comparison
├── evidence/                    logs 01-09, pipeline_report.md, throughput_report.md, routing_log.jsonl
├── samples/, prompts/, schema.sql, docker-compose.yml, run_demo.ps1, .env.example
└── korra/
    ├── Dockerfile               stage 1: build + test the C tool; stage 2: runtime (entrypoint korra-pipe)
    ├── pyproject.toml, requirements.txt, .dockerignore, tools/ (Project 07/08)
    └── src/
        ├── korra_react/         Project 12 (unchanged, reused for validation, DB tools, guards)
        ├── korra_multipath/     Project 14 agents + router (unchanged, reused)
        └── korra_pipeline/      Project 15
            ├── contracts.py     S1: stage records, identifiers, statuses, error codes
            ├── supervisor.py    S2: admission, status machine, dispatch ledger, write-once completion, in-order output
            ├── stages.py        S2/S3: the five stages (validate input, bubble, work, trace)
            ├── resources.py     S3: shared-resource arbiter (fixed claim order, wait, timeout)
            ├── pipeline.py      S3/S4: sequential and overlapped runners, bounded queues, backpressure
            ├── timing.py        S4: timing diagrams from the measured trace
            └── cli.py           ask / batch / compare / validate / coordination / export-schemas / mp / legacy
```

## Setup

Docker Desktop must be running. Create `.env` beside `docker-compose.yml` (never submitted):
```
POSTGRES_PASSWORD=choose_a_password
OPENAI_API_KEY=sk-...        (optional: only for the Project 12 "legacy ask")
```

## Run

Full demonstration (build, routing, coordination, overlapped batch, sequential vs overlapped,
test matrix, database failure, regression). Logs go to `evidence\`, charts to `diagrams\`:
```
powershell -ExecutionPolicy Bypass -File run_demo.ps1
```

By hand:
```
docker compose build korra
docker compose up -d --wait db

# one request, full stage trace (ids, status path, stage times, resource waits)
docker compose run --rm korra ask --role instructor --name "Prof Nunez" "Who is enrolled in COMPE475?"
docker compose run --rm korra ask --json --role instructor "Check whether the courses and emails in samples/enrollment_check.py exist in the database"

# many requests
docker compose run --rm korra batch --mode overlapped --stage-ms 50
docker compose run --rm korra compare --stage-ms 50          # sequential vs overlapped + timing PNGs

# tests
docker compose run --rm korra coordination                   # 10 supervisor/resource rules
docker compose run --rm korra validate                       # 51-case matrix -> evidence/pipeline_report.md
docker compose run --rm korra export-schemas --out contracts/pipeline

# earlier Korra still works
docker compose run --rm korra mp validate --cases tests/multipath_cases.json --out evidence/p14_regression
docker compose run --rm korra legacy show-prompt --role student --email lia@sdsu.edu
docker compose down
```

`--stage-ms N` adds N ms of **simulated** service time to every stage (it stands in for work
such as a model call, so the stages are comparable). `compare` reports both the simulated
run and a real-work-only run.

## Results (Docker, `run_demo.ps1`, 2026-11-16)

| Check | Result |
|---|---|
| Test matrix (`validate`) | **51/51 passed**: 29 Project 14 routed cases through the pipeline + 22 pipeline cases |
| Routing accuracy through the pipeline | **29/29** (same routes as Project 14, now in one overlapped batch) |
| Coordination rules (`coordination`) | **10/10**: duplicate dispatch / completion / request refused, illegal status change refused, `student_db` never > 1 user, in-order output, stalls instead of overflow, `pipeline_busy` on reject policy, resource-wait timeout, same answers in both modes |
| Sequential vs overlapped, 50 ms/stage | throughput **3.47 → 11.73 req/s (3.38×)**, mean latency **288 → 534 ms (1.85× slower)** |
| Sequential vs overlapped, real work only | 1.22× (ideal 1.33×: S4 dominates, the slowest stage sets the rate) |
| Project 14 regression | 37/37 passed; Project 07 C tool 28 checks pass in the Docker build; P12 secret scan passed |

Stage failures shown: invalid caller (S1), injected failure in S2, S3, S4, corrupted S3
output rejected by S4's input check, work-item timeout (`incomplete`, partial result
reported), resource-wait timeout, database stopped (agent `tool_failure` inside a normal
stage). Every one still ends with exactly one `PipelineResponse`.

## Screenshots to add (`evidence/screenshots/`)

Terminal screenshots of the Docker run are in `evidence/screenshots/` (01-20). Suggested views:

1. `01_stage_trace_database.png`: `ask ... "Who is enrolled in COMPE475?"` (status path + 5 stage rows)
2. `02_dependent_combined.png`: `ask --json ...enrollment_check.py...` (w0 → w1 data dependency)
3. `03_unsupported_bubble.png`: the "Add a new student" request (S3/S4 `skipped`, S5 refuses)
4. `04_coordination.png`: `coordination` (10 PASS lines)
5. `05_overlapped_batch.png`: `batch --mode overlapped --stage-ms 50` (text timing diagram + resource waits)
6. `06_compare_table.png`: the two summary tables from `compare`
7. `07_test_matrix.png`: the end of `validate` (`RESULT: 51/51 passed`)
8. `08_docker_ps.png`: `docker compose ps` showing `korra15-db` healthy

## Security

- No key or password in the image (`.env` is in `.dockerignore`; credentials come from `env_file`).
- The database is only read; the Project 12 privacy filter still applies inside S4.
- Stage failures keep only the exception type and a short message; answers and every routing
  log line pass through Project 12 `guards.redact`. The secret scan runs on `evidence/`.
