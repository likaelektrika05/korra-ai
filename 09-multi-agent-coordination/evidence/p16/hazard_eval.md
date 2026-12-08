# Cost of hazard management (Project 16, measured)

Every number is the mean of 3 run(s). `stage_ms` is SIMULATED service time per stage (it stands in for work such as a model call, as in Project 15); `writeback_ms` is SIMULATED commit latency (validate, redact, store a result).

## E1 Structural hazards: 10-request workload, overlapped, 50 ms/stage

| policy | throughput req/s | mean latency ms | structural hazards | stall ms total |
|---|---|---|---|---|
| student_db capacity 1 (Project 15/16 default) | 12.5 | 488.4 | 4 | 163.7 |
| student_db capacity 2 (what-if: 2nd connection) | 12.9 | 485.9 | 1 | 31.7 |
| capacity 1, one S4 worker (no overlap in S4) | 9.6 | 646.3 | 0 | 0 |

Every structural hazard is a stall: correctness is kept (max 1 user of student_db) and the price is waiting time. A second connection slot removes most stalls; one S4 worker removes them too, but only because S4 no longer overlaps at all, so throughput drops.

## E2 Data hazards: 6 identical requests, overlapped, 40 ms process + 30 ms write-back

| policy | throughput req/s | mean latency ms | data hazards | data stall ms total |
|---|---|---|---|---|
| dependent C1: single-issue (Project 15) | 8.7 | 443.7 | 0 | 0 |
| dependent C1: multi-issue, forwarding OFF | 8.9 | 429.2 | 6 | 527.6 |
| dependent C1: multi-issue, forwarding ON | 11.5 | 337.2 | 6 | 302.1 |
| independent C2: single-issue (Project 15) | 9.2 | 420.2 | 0 | 0 |
| independent C2: multi-issue | 12.7 | 297.9 | 0 | 0 |

Single-issue never sees a data hazard (the consumer simply runs after the producer committed). Multi-issue starts the consumer early, so the RAW hazard must be detected; with forwarding the consumer gets the value at publish time and skips the write-back wait. Multi-issue pays off most for independent requests (the two items overlap); for dependent ones the dependency itself limits the overlap.

## E3 Control hazards: one request, 30 ms/stage; amended to 'Analyze samples/grade_calc.py'

| policy | latency ms | stages run | wasted work ms | squashed items |
|---|---|---|---|---|
| no hazard (reference: analyze file) | 196.7 | 5 | 0 | 0 |
| decision fails once -> retry | 238.4 | 5 | 0 | 0 |
| amend during S2 -> reroute at S3 entry | 236.4 | 6 | 30.9 | 0 |
| amend during S4 -> flush + reroute | 338.0 | 7 | 124.8 | 1 |
| amend at S5 entry -> flush + replay S2-S4 | 328.9 | 8 | 131.1 | 0 |
| cancel during S4 -> flush | 178.4 | 5 | 114.7 | 1 |

The later the path changes, the more work is thrown away (like a branch resolved late in a deeper pipeline): an amendment seen before S3 costs only the S2 that already ran; one seen in S4 or S5 flushes finished work and replays S2..S4. A cancel is cheapest for the pipeline (no replay) and ends with one 'cancelled' response.

## E4 Integrated: overlapped, 20 ms/stage

| policy | requests | throughput req/s | mean latency ms | hazards | hazard cost ms | invariants ok |
|---|---|---|---|---|---|---|
| 10-request workload (Project 15) | 10 | 20.2 | 288.8 | 5 | 213.1 | 1 |
| H22 integrated batch (15 requests, all classes) | 15 | 20.4 | 382.7 | 13.7 | 630.6 | 1 |

Hazard handling keeps every answer correct; the cost shows up as stall and replay time, so latency rises while throughput stays close to the clean workload.
