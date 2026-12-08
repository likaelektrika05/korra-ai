# Korra hazard matrix (Project 16)

Scenarios: 22 · passed: 22 · each run 3x (identical hazard signature required)

| ID | Class | Scenario | Hazards detected -> resolution | Final | Result |
|---|---|---|---|---|---|
| H01 | structural | student_db busy: second request stalls until the holder releases | structural/resource_busy -> stall | Q-H01A: answered, Q-H01B: answered | PASS |
| H02 | structural | oldest request first: grants follow admission order, not asking order | structural/resource_busy -> stall | Q-H02A: answered, Q-H02B: answered, Q-H02C: answered, Q-H02D: answered | PASS |
| H03 | structural | C tool busy (capacity 1); samples_store has room (capacity 2): no hazard there | structural/resource_busy -> stall | Q-H03A: answered, Q-H03B: answered | PASS |
| H04 | structural | schedule around the stall: the code item of a combined request runs while its DB item waits | structural/resource_busy -> stall | Q-H04A: answered, Q-H04B: answered | PASS |
| H05 | structural | holder never lets go: the waiter gives up (timeout) and every resource is released | structural/resource_busy -> timeout_release | Q-H05A: answered, Q-H05B: incomplete | PASS |
| H06 | data | RAW inside a request: w1 stalls on w0, then w0's value is FORWARDED | data/raw_pending_producer -> stall_then_forward | Q-H06: answered | PASS |
| H07 | data | forwarding OFF: the consumer must wait until the producer's result is committed | data/raw_pending_producer -> stall_until_commit | Q-H07: answered | PASS |
| H08 | data | forwarding ON, same write-back delay: the consumer starts before the commit | data/raw_pending_producer -> stall_then_forward | Q-H08: answered | PASS |
| H09 | data | producer fails (file not found): consumer squashed, database never touched | data/producer_failed -> squash_consumer; data/raw_pending_producer -> stall | Q-H09: error | PASS |
| H10 | data | producer times out: waiting consumer released at once (no hang), request incomplete | data/producer_failed -> squash_consumer; data/raw_pending_producer -> stall | Q-H10: incomplete | PASS |
| H11 | control | route unresolved (ambiguous): nothing is issued on a guess | control/route_unresolved -> no_dispatch | Q-H11: needs_clarification | PASS |
| H12 | control | decision fails once (transient): retried, then the normal path | control/decision_failed -> retry | Q-H12: answered | PASS |
| H13 | control | decision keeps failing: retry budget used up, controlled error, nothing dispatched | control/decision_failed -> retry_exhausted | Q-H13: error | PASS |
| H14 | control | amended while S2 works on the old text: rerouted at S3 entry, no work to flush | control/route_changed -> reroute | Q-H14: answered (e1) | PASS |
| H15 | control | amended while its DB item runs: stale result discarded, path flushed, rerouted | control/route_changed -> flush_reroute; control/stale_result -> discard | Q-H15: answered (e1) | PASS |
| H16 | control | control beats structural: amended while waiting for student_db, wait abandoned | control/route_changed -> flush_reroute; structural/resource_busy -> stall | Q-H16A: answered, Q-H16B: answered (e1) | PASS |
| H17 | control | cancelled while its item runs: flushed, no result kept, one 'cancelled' response | control/request_cancelled -> flush_cancel; control/stale_result -> discard | Q-H17: cancelled | PASS |
| H18 | control | control beats data: cancelled while the consumer waits on its producer | control/request_cancelled -> flush_cancel; control/stale_result -> discard; data/raw_pending_producer -> stall | Q-H18: cancelled | PASS |
| H19 | control | a stale result reaches S5 (injected late writer): the S5 guard drops it | control/route_changed -> flush_reroute; control/stale_result -> discard | Q-H19: answered (e1) | PASS |
| H20 | control | amended at S5 entry (before the commit point): S5 replays S2-S4 for the new path | control/route_changed -> flush_reroute | Q-H20: answered (e1) | PASS |
| H21 | control | amend after the commit point: refused (too late), original answer stands | none | Q-H21: answered | PASS |
| H22 | integrated | integrated: 15 overlapped requests, every hazard class at once, all answers correct | control/decision_failed -> retry; control/request_cancelled -> flush_cancel; control/route_changed -> flush_reroute; control/route_unresolved -> no_dispatch; control/stale_result -> discard; data/raw_pending_producer -> stall_then_forward; structural/resource_busy -> stall | 12 answered, 1 refused, 1 cancelled, 1 needs_clarification | PASS |

## Checks per scenario

### H01 student_db busy: second request stalls until the holder releases
- ok `detected` Q-H01B: structural/resource_busy -> H-001 stall (34 ms) (expected stall)
- ok `before` Q-H01B: resource_busy detected at 41.1 ms <= 'granted:Q-H01B/S4/w0:student_db' at 75.5 ms
- ok `before` Q-H01B: resource_busy detected at 41.1 ms <= 'released:Q-H01A/S4/w0:student_db' at 74.6 ms
- ok `correct` Q-H01A: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `correct` Q-H01B: database/answered == reference for "Who is enrolled in CS101?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H02 oldest request first: grants follow admission order, not asking order
- ok `detected` Q-H02B: structural/resource_busy -> H-003 stall (17 ms) (expected stall)
- ok `detected` Q-H02C: structural/resource_busy -> H-001 stall (148 ms) (expected stall)
- ok `detected` Q-H02D: structural/resource_busy -> H-002 stall (182 ms) (expected stall)
- ok `asked_order` student_db requested (while busy) in order ['Q-H02C', 'Q-H02D', 'Q-H02B']
- ok `grant_order` student_db granted in order ['Q-H02A', 'Q-H02B', 'Q-H02C', 'Q-H02D'] (oldest first)
- ok `correct` Q-H02A: database/answered == reference for "List all courses"
- ok `correct` Q-H02B: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `correct` Q-H02C: database/answered == reference for "Who is enrolled in CS101?"
- ok `correct` Q-H02D: database/answered == reference for "Who is enrolled in MATH150?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 4, finished 4, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H03 C tool busy (capacity 1); samples_store has room (capacity 2): no hazard there
- ok `detected` Q-H03B: structural/resource_busy -> H-001 stall (23 ms) (expected stall)
- ok `before` Q-H03B: resource_busy detected at 100.6 ms <= 'granted:Q-H03B/S4/w0:file_stats_tool' at 124.0 ms
- ok `resource` Q-H03B: conflict on file_stats_tool
- ok `no_hazard` hazards on samples_store: 0 (used 2x, max 1 at once)
- ok `correct` Q-H03A: code/answered == reference for "How many lines and words are in samples/"
- ok `correct` Q-H03B: code/answered == reference for "Analyze samples/grade_calc.py"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H04 schedule around the stall: the code item of a combined request runs while its DB item waits
- ok `detected` Q-H04B: structural/resource_busy -> H-001 stall (26 ms) (expected stall)
- ok `order` 'committed:Q-H04B/S4/w1' at 17.75 ms before 'granted:Q-H04B/S4/w0:student_db' at 40.06 ms
- ok `correct` Q-H04A: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `correct` Q-H04B: combined/answered == reference for "Show the roster for CS101 and count the "
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 3, finished 3, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H05 holder never lets go: the waiter gives up (timeout) and every resource is released
- ok `detected` Q-H05B: structural/resource_busy -> H-001 timeout_release (300 ms) (expected timeout_release)
- ok `never` 'granted:Q-H05B/S4/w0:student_db' never happened
- ok `status` Q-H05B: final status incomplete
- ok `correct` Q-H05A: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 1, squashed 1, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H06 RAW inside a request: w1 stalls on w0, then w0's value is FORWARDED
- ok `detected` Q-H06: data/raw_pending_producer -> H-001 stall_then_forward (60 ms) (expected stall_then_forward)
- ok `before` Q-H06: raw_pending_producer detected at 2.7 ms <= 'granted:Q-H06/S4/w1:student_db' at 63.2 ms
- ok `before` Q-H06: raw_pending_producer detected at 2.7 ms <= 'published:Q-H06/S4/w0' at 62.2 ms
- ok `correct` Q-H06: combined/answered == reference for "Check whether the courses and emails in "
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H07 forwarding OFF: the consumer must wait until the producer's result is committed
- ok `detected` Q-H07: data/raw_pending_producer -> H-001 stall_until_commit (109 ms) (expected stall_until_commit)
- ok `order` 'committed:Q-H07/S4/w0' at 112.34 ms before 'granted:Q-H07/S4/w1:student_db' at 113.6 ms
- ok `correct` Q-H07: combined/answered == reference for "Check whether the courses and emails in "
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H08 forwarding ON, same write-back delay: the consumer starts before the commit
- ok `detected` Q-H08: data/raw_pending_producer -> H-001 stall_then_forward (46 ms) (expected stall_then_forward)
- ok `order` 'granted:Q-H08/S4/w1:student_db' at 49.65 ms before 'committed:Q-H08/S4/w0' at 109.4 ms
- ok `correct` Q-H08: combined/answered == reference for "Check whether the courses and emails in "
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H09 producer fails (file not found): consumer squashed, database never touched
- ok `detected` Q-H09: data/raw_pending_producer -> H-001 stall (32 ms) (expected stall)
- ok `detected` Q-H09: data/producer_failed -> H-002 squash_consumer (0 ms) (expected squash_consumer)
- ok `never` 'granted:Q-H09/S4/w1:student_db' never happened
- ok `correct` Q-H09: combined/error == reference for "Check whether the courses and emails in "
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H10 producer times out: waiting consumer released at once (no hang), request incomplete
- ok `detected` Q-H10: data/raw_pending_producer -> H-001 stall (301 ms) (expected stall)
- ok `detected` Q-H10: data/producer_failed -> H-002 squash_consumer (0 ms) (expected squash_consumer)
- ok `never` 'granted:Q-H10/S4/w1:student_db' never happened
- ok `status` Q-H10: final status incomplete
- ok `no_hang` Q-H10: latency 306 ms (limit 1500)
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 1, squashed 1, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H11 route unresolved (ambiguous): nothing is issued on a guess
- ok `detected` Q-H11: control/route_unresolved -> H-001 no_dispatch (0 ms) (expected no_dispatch)
- ok `no_dispatch` Q-H11: work items issued: none
- ok `correct` Q-H11: ambiguous/needs_clarification == reference for "What is the GPA?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 0, finished 0, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H12 decision fails once (transient): retried, then the normal path
- ok `detected` Q-H12: control/decision_failed -> H-001 retry (21 ms) (expected retry)
- ok `correct` Q-H12: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 1, finished 1, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H13 decision keeps failing: retry budget used up, controlled error, nothing dispatched
- ok `detected` Q-H13: control/decision_failed -> H-001 retry_exhausted (20 ms) (expected retry_exhausted)
- ok `status` Q-H13: final status error
- ok `reason` Q-H13: reason decision_failed
- ok `no_dispatch` Q-H13: work items issued: none
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 0, finished 0, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H14 amended while S2 works on the old text: rerouted at S3 entry, no work to flush
- ok `detected` Q-H14: control/route_changed -> H-001 reroute (81 ms) (expected reroute)
- ok `stage` Q-H14: route_changed detected in ['dispatch'] (expected dispatch)
- ok `epoch` Q-H14: final path epoch 1
- ok `no_old_work` Q-H14: work items issued on the old path: none
- ok `correct` Q-H14: code/answered == reference for "Analyze samples/grade_calc.py"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 1, finished 1, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H15 amended while its DB item runs: stale result discarded, path flushed, rerouted
- ok `detected` Q-H15: control/stale_result -> H-001 discard (40 ms) (expected discard)
- ok `detected` Q-H15: control/route_changed -> H-002 flush_reroute (41 ms) (expected flush_reroute)
- ok `before` Q-H15: route_changed detected at 47.1 ms <= 'committing:Q-H15' at 96.1 ms
- ok `never` 'committed:Q-H15/S4/w0' never happened
- ok `epoch` Q-H15: final path epoch 1
- ok `no_stale_data` Q-H15: old-path text in answer: none
- ok `correct` Q-H15: database/answered == reference for "Who is enrolled in CS101?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 1, squashed 1, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H16 control beats structural: amended while waiting for student_db, wait abandoned
- ok `detected` Q-H16B: structural/resource_busy -> H-001 stall (20 ms) (expected stall)
- ok `detected` Q-H16B: control/route_changed -> H-002 flush_reroute (1 ms) (expected flush_reroute)
- ok `order` 'committing:Q-H16B' at 91.73 ms before 'released:Q-H16A/S4/w0:student_db' at 100.39 ms
- ok `never` 'granted:Q-H16B/S4/w0:student_db' never happened
- ok `epoch` Q-H16B: final path epoch 1
- ok `correct` Q-H16A: database/answered == reference for "List all courses"
- ok `correct` Q-H16B: code/answered == reference for "Analyze samples/grade_calc.py"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 3, finished 2, squashed 1, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H17 cancelled while its item runs: flushed, no result kept, one 'cancelled' response
- ok `detected` Q-H17: control/request_cancelled -> H-002 flush_cancel (29 ms) (expected flush_cancel)
- ok `never` 'committed:Q-H17/S4/w0' never happened
- ok `status` Q-H17: final status cancelled
- ok `no_results` Q-H17: 0 result(s) kept
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 1, finished 0, squashed 1, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H18 control beats data: cancelled while the consumer waits on its producer
- ok `detected` Q-H18: data/raw_pending_producer -> H-001 stall (0 ms) (expected stall)
- ok `detected` Q-H18: control/request_cancelled -> H-003 flush_cancel (315 ms) (expected flush_cancel)
- ok `never` 'granted:Q-H18/S4/w1:student_db' never happened
- ok `never` 'committed:Q-H18/S4/w0' never happened
- ok `status` Q-H18: final status cancelled
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 0, squashed 2, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H19 a stale result reaches S5 (injected late writer): the S5 guard drops it
- ok `detected` Q-H19: control/route_changed -> H-002 flush_reroute (18 ms) (expected flush_reroute)
- ok `stage` Q-H19: stale_result detected in ['process', 'synthesize'] (expected synthesize)
- ok `epoch` Q-H19: final path epoch 1
- ok `no_stale_data` Q-H19: old-path text in answer: none
- ok `correct` Q-H19: database/answered == reference for "Who is enrolled in CS101?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 1, squashed 1, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H20 amended at S5 entry (before the commit point): S5 replays S2-S4 for the new path
- ok `detected` Q-H20: control/route_changed -> H-001 flush_reroute (16 ms) (expected flush_reroute)
- ok `before` Q-H20: route_changed detected at 167.7 ms <= 'committing:Q-H20' at 183.2 ms
- ok `stage` Q-H20: route_changed detected in ['synthesize'] (expected synthesize)
- ok `epoch` Q-H20: final path epoch 1
- ok `correct` Q-H20: code/answered == reference for "How many lines and words are in samples/"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H21 amend after the commit point: refused (too late), original answer stands
- ok `epoch` Q-H21: final path epoch 0
- ok `no_hazard` Q-H21: 0 hazard(s)
- ok `refused` Q-H21: action -> amend_too_late: the response is already being committed
- ok `correct` Q-H21: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 1, finished 1, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True

### H22 integrated: 15 overlapped requests, every hazard class at once, all answers correct
- ok `detected` Q-H22-D: data/raw_pending_producer -> H-007 stall_then_forward (36 ms) (expected stall_then_forward)
- ok `detected` Q-H22-M: control/route_changed -> H-011 flush_reroute (82 ms) (expected flush_reroute)
- ok `detected` Q-H22-X: control/request_cancelled -> H-013 flush_cancel (98 ms) (expected flush_cancel)
- ok `detected` Q-H22-A: control/route_unresolved -> H-006 no_dispatch (0 ms) (expected no_dispatch)
- ok `detected` Q-H22-R: control/decision_failed -> H-008 retry (20 ms) (expected retry)
- ok `status` Q-H22-X: final status cancelled
- ok `classes` hazard classes seen: ['control', 'data', 'structural']
- ok `correct` 14/14 answers equal their reference (final text alone, sequential, single-issue)
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 17, finished 15, squashed 2, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 3 run(s), identical hazard signature: True
