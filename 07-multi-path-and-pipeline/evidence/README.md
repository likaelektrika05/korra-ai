# Evidence index (Project 15)

| File | Rubric section | What it shows |
|---|---|---|
| `01_contracts.log` | S1 | JSON Schemas exported for every interstage record (`contracts/pipeline/`) |
| `02_routing_dispatch.log` | S2 | one request at a time: request id, status path, five stage rows, work items, resources, final response (database, code, dependent combined with full JSON, independent combined, student privacy, unsupported, injection, ambiguous, invalid caller) |
| `03_coordination.log` | S2/S3 | duplicate dispatch / completion / request refused, illegal transition refused, `student_db` conflicts with max 1 user, in-order output, backpressure (block and reject), resource-wait timeout, identical answers |
| `04_overlapped_batch.log` | S3 | 10 overlapped requests: text timing diagram, resource waits, stalls, metrics |
| `05_sequential_vs_overlapped.log` | S4 | measured throughput and latency in both modes (simulated 50 ms/stage and real work only) |
| `06_test_matrix.log` | S4 | 51-case matrix: routing accuracy, stage failures, coordination |
| `07_database_down.log` | S4 | real agent failure (database stopped) inside the pipeline |
| `08_regression.log` | S4 | Project 14 37/37, Project 07/08 C tool, Project 12 prompt + secret scan |
| `09_routing_log.log` | S2 | the last routing-log lines (one per request, no secrets) |
| `pipeline_report.md`, `pipeline_results.json` | S4 | test matrix table + full traces |
| `throughput_report.md`, `throughput.json` | S4 | comparison tables, text timing diagrams, raw timelines |
| `routing_log.jsonl` | S2 | every request: id, seq, mode, route, rule, plan, steps, status history, resource waits |
| `p14_regression/` | S4 | Project 14 validation report re-run |
| `screenshots/` | all | terminal screenshots (see README) |

The header of each log says where it was produced: `(Docker)` from `run_demo.ps1`, or
`(local run ...)` from the same commands run directly with Python and PostgreSQL.
