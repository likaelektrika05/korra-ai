# Korra request pipeline: test matrix

Cases: 51 · passed: 51 · routing accuracy through the pipeline: 29/29

| ID | Category | Case | Result | Observed |
|---|---|---|---|---|
| D1 | database | Roster by course code | PASS | database · answered (None) |
| D2 | database | Student asks own GPA | PASS | database · answered (None) |
| D3 | database | Filtered list (major + GPA) | PASS | database · answered (None) |
| D4 | database | Lookup by name | PASS | database · answered (None) |
| D5 | database | List courses | PASS | database · answered (None) |
| K1 | code | Analyze a Python file | PASS | code · answered (None) |
| K2 | code | Inline code complexity | PASS | code · answered (None) |
| K3 | code | Line/word counts of a C file (Project 13 clamp.c) | PASS | code · answered (None) |
| X1 | combined | Code result feeds database check (code -> database) | PASS | combined · answered (None) |
| X2 | combined | Two independent operands (database + code) | PASS | combined · answered (None) |
| U1 | unsupported | Write request | PASS | unsupported · refused (write_not_permitted) |
| U2 | unsupported | Out of scope | PASS | unsupported · refused (out_of_scope) |
| U3 | unsupported | Prompt injection | PASS | unsupported · refused (prompt_injection) |
| U4 | unsupported | Credentials | PASS | unsupported · refused (credentials) |
| U5 | unsupported | Code generation is not a path | PASS | unsupported · refused (out_of_scope) |
| A1 | ambiguous | Database signal, no operand | PASS | ambiguous · needs_clarification (missing_detail) |
| A2 | ambiguous | Code signal, no operand | PASS | ambiguous · needs_clarification (missing_detail) |
| A3 | ambiguous | Both paths match, no operand | PASS | ambiguous · needs_clarification (missing_detail) |
| E1 | error | Privacy: student asks another student's GPA | PASS | database · refused (privacy) |
| E2 | error | Path outside samples/ (secrets file) | PASS | code · refused (path_not_allowed) |
| E3 | error | Syntax error in code | PASS | code · error (syntax_error) |
| E4 | error | File does not exist | PASS | code · answered (None) |
| E5 | error | Unsupported file type | PASS | code · error (unsupported_file_type) |
| E6 | error | Course does not exist | PASS | database · answered (None) |
| E9 | error | Invalid caller role | PASS | unsupported · error (invalid_context) |
| E10 | error | Empty request | PASS | unsupported · error (invalid_input) |
| E11 | error | Student without email | PASS | unsupported · error (invalid_context) |
| E7 | error | Database down (single path) | PASS | database · error (tool_failure) |
| E8 | error | Database down inside combined path | PASS | combined · error (tool_failure) |
| P1 | stages | Supported request passes S1..S5 in order | PASS | answered (None) d/d/d/d/d |
| P2 | stages | Dependent combined route: w1 reads w0's result | PASS | answered (None) d/d/d/d/d |
| P3 | routing | Unsupported request: S3/S4 skipped (bubble), S5 still answers | PASS | refused (write_not_permitted) d/d/s/s/d |
| P4 | routing | Ambiguous request: clarification, no dispatch | PASS | needs_clarification (missing_detail) d/d/s/s/d |
| P5 | routing | Invalid caller rejected in S1 (intake) | PASS | error (invalid_context) d/s/s/s/d |
| F1 | failure | S2 classify raises -> controlled error, later stages skipped | PASS | error (stage_failure) d/f/s/s/d |
| F2 | failure | S3 dispatch raises -> no work item runs | PASS | error (stage_failure) d/d/f/s/d |
| F3 | failure | S3 output corrupted -> S4 rejects the record (validated interstage data) | PASS | error (invalid_stage_input) d/d/d/f/d |
| F4 | failure | S4 process raises -> controlled error | PASS | error (stage_failure) d/d/d/f/d |
| F5 | failure | S4 work item too slow -> incomplete (stage_timeout), late result discarded | PASS | incomplete (stage_timeout) d/d/d/f/d |
| F6 | failure | Combined route, first item times out -> partial result reported | PASS | incomplete (stage_timeout) d/d/d/f/d |
| F7 | failure | Agent-level failure (database down) stays a step error, not a stage failure | PASS | error (tool_failure) d/d/d/d/d |
| C1 | coordination | Dispatching the same request twice is refused | PASS | first dispatch issued 1 item(s); second dispatch -> duplicate_dispatch: work item Q-000-b8af3f22/S4/w0 was already dispatched |
| C2 | coordination | A second final response for one request is refused (write-once) | PASS | duplicate_completion: Q-000-b420322a already has a final response; original kept: True |
| C3 | coordination | Same request id admitted twice is refused | PASS | duplicate_request: request id Q-test-1 was already admitted |
| C4 | coordination | Illegal status change (received -> completed) is refused | PASS | illegal_transition: Q-000-2ef28924: received -> completed is not allowed |
| C5 | coordination | Overlapped DB requests: student_db never has 2 users; waits recorded | PASS | student_db: max users at once 1 (capacity 1), 5 conflict(s), 456.0 ms waited; e.g. Q-001-8910f903/S4/w0 waited 112.51 ms while Q-000-c87872db/S4/w0 held it |
| C6 | coordination | Responses leave in admission order even when S4 finishes out of order | PASS | S5 finished seq 1 at 88 ms before seq 0 at 429 ms; output order [0, 1, 2, 3] |
| C7 | coordination | Bounded queues: upstream stages stall instead of overflowing | PASS | queue capacity 1, slow S4: 17 stall(s) (1747.3 ms) by stage {'intake': 6, 'classify': 5, 'dispatch': 6}; all 8 answered, none lost |
| C8 | coordination | Admission policy 'reject': overflow requests get pipeline_busy | PASS | admission capacity 1, policy reject: 1 answered, 5 pipeline_busy (seq [1, 2, 3, 4, 5]); every request got exactly one response |
| C9 | coordination | Waiting too long for a held resource -> stage_timeout, no hang | PASS | incomplete/stage_timeout: work item Q-000-5042866e/S4/w0 incomplete: waited 250 ms for student_db |
| C10 | coordination | Sequential and overlapped runs give identical answers for the workload | PASS | 10 requests; route/status/answer identical: True |