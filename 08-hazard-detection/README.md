# Korra: Hazard Detection and Resolution (Project 16)

Lia Surguladze · COMPE 475, Fall 2026

Project 16 extends the Project 15 five-stage request pipeline
(**intake → classify → dispatch → process → synthesize**) with explicit **structural**,
**data** and **control** hazard detection and resolution. Every hazard is detected before
the unsafe access or completion, classified, given a priority (control > data >
structural), resolved with a named strategy (stall, forward, squash, retry, flush +
reroute, cancel, discard) and recorded in the request's trace and the routing log. After
every batch a recovery check proves the pipeline ended in a consistent state.

The full specification, detection table, results and trade-offs are in
**`HAZARDS.md`**. The Project 15 pipeline specification is still in `PIPELINE.md`.

## What changed since Project 15

| Area | Project 15 | Project 16 |
|---|---|---|
| Structural | semaphores, random wake-up order | arbiter: `resource_busy` detected before the grant (holder known), stall **oldest request first**, wait abandoned if the path turns stale, timeout releases everything |
| Data | S4 ran a request's items one by one | **multi-issue S4** + **scoreboard**: RAW detected before the consumer claims anything; stall, then **forward** from the producer's output latch (or wait for the commit); failed/timed-out producer squashes its consumer |
| Control | route fixed before dispatch; no way to change a request | **path epochs**: amend/cancel in flight; control check at every stage entry and around every work item; **flush + reroute**, **cancel**, decision **retry**, S5 **stale-path guard** and **commit point** |
| Recovery | | 7 invariants after every batch (resources free, scoreboard empty, every item ends once, no stale result, ...) |
| Status machine | 8 states | + `redirected`, `cancelled` |

## Contents

```
Surguladze_Lia_Project16/
├── README.md
├── HAZARDS.md                     S1-S4: hazard model, identifiers, detection table, priority,
│                                  resolution design, recovery, measured results, trade-offs
├── PIPELINE.md, ARCHITECTURE_P14.md   Project 15 / 14 specifications (base)
├── contracts/pipeline/            JSON Schemas (records now carry path_epoch; HazardEvent)
├── diagrams/p16/                  S1/S4: hazard diagrams (.mmd + .png) and MEASURED hazard
│                                  timing diagrams, forwarding timeline, evaluation chart
├── diagrams/                      Project 15 pipeline diagrams (base)
├── evidence/                      logs 01-09, hazard_report.md, hazard_eval.md, json, routing log
├── tests/                         Project 15 cases + workload (hazard scenarios: hazard_tests.py)
├── samples/, prompts/, schema.sql, docker-compose.yml, run_demo.ps1, RUN_ME.bat, .env.example
└── korra/
    ├── Dockerfile                 stage 1 builds + tests the C tool; stage 2 runtime (korra-pipe)
    └── src/korra_pipeline/
        ├── hazards.py             NEW  hazard unit: events, priorities, scoreboard, signals,
        │                               recovery invariants
        ├── hazard_tests.py        NEW  22-scenario hazard matrix + cost evaluation
        ├── resources.py           S2: structural arbiter (detect before grant, oldest first)
        ├── stages.py              S2/S3: control checks, multi-issue S4, forwarding,
        │                               flush/reroute/cancel, S5 stale guard + commit point
        ├── supervisor.py          S3: path epochs, amend/cancel, squash ledger, commit point
        ├── contracts.py           S1: HazardEvent, path_epoch, new statuses/codes
        ├── pipeline.py            S4: hazard unit per batch, scripted amend/cancel, recovery check
        ├── timing.py              S4: hazard timing diagrams
        └── cli.py                 ask (--amend / --cancel-at), hazards, hazard-eval, + Project 15 commands
```

## Setup

Docker Desktop must be running. Create `.env` beside `docker-compose.yml` (never submitted):
```
copy .env.example .env
```
and set `POSTGRES_PASSWORD` (the OpenAI key is only needed for the Project 12 `legacy ask`).

## Run

Full demonstration (build, the three hazard classes, the 22-scenario matrix, the cost
evaluation, Project 15/14 regression, database failure, routing log). Logs go to
`evidence\`, charts to `diagrams\p16\`:
```
powershell -ExecutionPolicy Bypass -File run_demo.ps1
```
(or double-click `RUN_ME.bat`; `RUN_REST.bat` re-runs everything after the build).

By hand:
```
docker compose build korra
docker compose up -d --wait db

# the hazard matrix (22 scenarios, 3 runs each) and the cost evaluation
docker compose run --rm korra hazards --repeat 3
docker compose run --rm korra hazards --only H15 --repeat 1 --verbose
docker compose run --rm korra hazard-eval --repeat 3

# one request with a live control hazard (amend while its DB item holds student_db)
docker compose run --rm korra ask --role instructor --name "Prof Nunez" --amend "Who is enrolled in CS101?" --at "granted:Q-ASK/S4/w0:student_db" --hold "Who is enrolled in COMPE475?"
docker compose run --rm korra ask --role instructor --name "Prof Nunez" --cancel-at "granted:Q-ASK/S4/w0:student_db" --hold "Who is enrolled in COMPE475?"

# Project 15 still works
docker compose run --rm korra coordination
docker compose run --rm korra validate
docker compose down
```

`--stage-ms` / `stage_ms` and `writeback_ms` are **simulated** service times (they stand in
for work such as a model call or result persistence) and are labelled wherever they are used.

## Results (local run, 2026-11-19)

| Check | Result |
|---|---|
| Hazard matrix (`hazards --repeat 3`) | **22/22 passed**, identical hazard signature in every run; all 3 classes, integrated batch of 15 requests with 14/14 answers equal to their reference |
| Detection before unsafe completion | checked from the signal log in every scenario (e.g. H01 detected 32.7 ms, grant 44.9 ms) |
| Recovery invariants | 7/7 in all 22 scenarios |
| Forwarding (H07 vs H08) | consumer stall 101 → 41 ms |
| Data, 6 dependent requests | forwarding: latency 342 → 287 ms, throughput 11.4 → 13.6 req/s |
| Control, one request | amend in S2 wastes 31 ms of work; amend in S4/S5 ~105 ms (+68 % latency) |
| Regression | Project 15 matrix 51/51, coordination 10/10, Project 14 37/37, C tool tests pass, secret scan passed |

**These numbers are from a local run** (Python 3.13 + PostgreSQL 16) because Docker Hub was
not reachable where the code was built. `run_demo.ps1` reruns everything in Docker and
replaces the logs; the timings will differ a little, the pass/fail results should not.

## Screenshots to add (`evidence/screenshots/`)

1. `01_docker_build.png`: end of the build (C tool tests pass) and `docker compose ps` (db healthy)
2. `02_structural.png`: `hazards --only H01,H02 --verbose` (detected/before/grant order lines)
3. `03_data_forwarding.png`: `hazards --only H07,H08 --verbose` + `diagrams/p16/data_forwarding_items.png`
4. `04_control_amend.png`: the `ask --amend ...` trace (status path with `redirected`, squashed item, epoch 1 answer)
5. `05_control_cancel.png`: the `ask --cancel-at ...` trace
6. `06_hazard_matrix.png`: end of `hazards --repeat 3` (`RESULT: 22/22`)
7. `07_hazard_eval.png`: the four tables of `hazard-eval`
8. `08_regression.png`: `validate` (51/51) and `coordination` (10 PASS)

## Security

- No key or password in the image (`.env` is in `.dockerignore`; credentials come from `env_file`).
- The database is only read. Hazard events and the routing log hold ids, kinds and short notes
  only; answers and log lines pass through Project 12 `guards.redact`. The secret scan runs on `evidence/`.
- Amended text goes through the same Project 12 input cleaning as new requests.
