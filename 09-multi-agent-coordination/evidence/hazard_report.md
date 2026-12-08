# Korra hazard matrix (Project 16)

Scenarios: 2 · passed: 2 · each run 1x (identical hazard signature required)

| ID | Class | Scenario | Hazards detected -> resolution | Final | Result |
|---|---|---|---|---|---|
| H01 | structural | student_db busy: second request stalls until the holder releases | structural/resource_busy -> stall | Q-H01A: answered, Q-H01B: answered | PASS |
| H08 | data | forwarding ON, same write-back delay: the consumer starts before the commit | data/raw_pending_producer -> stall_then_forward | Q-H08: answered | PASS |

## Checks per scenario

### H01 student_db busy: second request stalls until the holder releases
- ok `detected` Q-H01B: structural/resource_busy -> H-001 stall (28 ms) (expected stall)
- ok `before` Q-H01B: resource_busy detected at 34.1 ms <= 'granted:Q-H01B/S4/w0:student_db' at 62.4 ms
- ok `before` Q-H01B: resource_busy detected at 34.1 ms <= 'released:Q-H01A/S4/w0:student_db' at 62.2 ms
- ok `correct` Q-H01A: database/answered == reference for "Who is enrolled in COMPE475?"
- ok `correct` Q-H01B: database/answered == reference for "Who is enrolled in CS101?"
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 1 run(s), identical hazard signature: True

### H08 forwarding ON, same write-back delay: the consumer starts before the commit
- ok `detected` Q-H08: data/raw_pending_producer -> H-001 stall_then_forward (85 ms) (expected stall_then_forward)
- ok `order` 'granted:Q-H08/S4/w1:student_db' at 91.35 ms before 'committed:Q-H08/S4/w0' at 150.58 ms
- ok `correct` Q-H08: combined/answered == reference for "Check whether the courses and emails in "
- ok `recovered` resources_released: in use after the batch: none
- ok `recovered` every_item_ends_once: issued 2, finished 2, squashed 0, both none, neither none
- ok `recovered` all 7 recovery invariants hold
- ok `deterministic` 1 run(s), identical hazard signature: True
