# Evidence index (Project 16)

| File | Rubric section | What it shows |
|---|---|---|
| `01_contracts.log` | S1 | JSON Schemas exported, incl. `HazardEvent` and `path_epoch` on every record |
| `02_structural.log` | S2 | H01-H05 verbose: resource_busy detected before the grant, holder, stall cost, oldest-first grant order, schedule-around, timeout release |
| `03_data.log` | S2 | H06-H10 verbose: RAW detected before the consumer's access, forwarding on/off, producer failure and timeout (consumer squashed, no hang) |
| `04_control.log` | S3 | H11-H21 verbose + live `ask --amend` and `ask --cancel-at` traces: no dispatch on ambiguity, retry, reroute, flush + reroute, cancel, stale-result discard, S5 guard, commit point |
| `05_hazard_matrix.log` | S4 | all 22 scenarios x 3 runs: `RESULT: 22/22` |
| `06_hazard_eval.log` | S4 | stalls, retries, flush cost, throughput/latency per policy |
| `07_regression.log` | S4 | Project 15 coordination 10/10 and matrix 51/51, Project 14 37/37, C tool, secret scan |
| `08_database_down.log` | S4 | real failure stays an ordinary error (not a hazard); recovery invariants hold |
| `09_routing_log.log` | S4 | last routing-log lines (path epoch + hazards per request, no secrets) |
| `hazard_report.md`, `hazard_results.json` | S4 | test matrix table, every check per scenario, full hazard events and traces |
| `hazard_eval.md`, `hazard_eval.json` | S4 | cost tables |
| `pipeline_report.md`, `pipeline_results.json`, `p14_regression/` | S4 | Project 15 / 14 regression reports |
| `routing_log.jsonl` | S4 | every request: id, route, status history, path epoch, hazards |
| `screenshots/` | all | terminal screenshots (see README) |

Measured charts are in `diagrams/p16/` (`hazard_timing_H*.png`, `data_forwarding_items.png`,
`hazard_eval.png`).

The header of each log says where it was produced: `(Docker)` from `run_demo.ps1`, or
`(local run ...)` from the same commands run directly with Python and PostgreSQL.
