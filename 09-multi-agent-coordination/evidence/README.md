# Project 17 evidence

| File | Shows | Rubric |
|---|---|---|
| `00_build.log` | Docker build (C tool tests), database healthy (written by `run_demo.ps1`) | packaging |
| `01_contracts.log` | coordination records exported as JSON Schemas (`contracts/coord/`) | S1 |
| `02_task_graph.log` | `plan`: questions → tasks, dependencies, levels, resources, critical path; M01-M02 | S1 |
| `03_parallel_run.log` | `run --workers 4`: full coordination trace (branch timing, state updates), task table, hazards, joined state, invariants; the N=1 baseline; M03-M06 | S2 |
| `04_policies.log` | timeout, cancellation, failure isolation, fail-fast, retry; M07-M11 | S2 |
| `05_sync.log` | race / lost update, duplicate completion, reducer, contention, deadlock, stale read, Project 16 hazards; M12-M18; unsafe vs locked run | S3 |
| `06_aggregate.log` | one digest for every N / backend / order; partial failure + timeout; LangGraph run; M19-M20 | S4 |
| `07_matrix.log`, `coord_report.md`, `coord_results.json` | the 20-scenario matrix, 3 runs each | all |
| `08_evaluate.log`, `coord_eval.md`, `coord_eval.json` | sequential vs concurrent: speedup, efficiency, Karp-Flatt, utilization, contention, overhead, bounds, LangGraph, weak scaling | S4 |
| `09_regression.log`, `hazard_report.md`, `pipeline_report.md` | Project 16 hazard matrix, Project 15/14 matrices, C tool, secret scan | S3 (hazard controls kept) |
| `10_database_down.log` | real failure: database stopped, code tasks finish, partial result | S2 / S4 |
| `11_routing_log.log`, `routing_log.jsonl` | one line per job written by the join (holding `routing_log`) | S3 |
| `run_N4.json` | machine-readable trace of the 4-worker run (events, task table, hazards, aggregate) | S2-S4 |
| `p16/` | the Project 16 evidence (base) | |

Charts: `diagrams/p17/`. Screenshots: see the list in the top-level `README.md`.
