# Project 17: sequential vs concurrent execution (measured)

Median of 3 runs per row. Simulated times are labelled in each profile. Speedup is relative to the coordinator with one worker (dataflow N=1).

Job: 13 agent tasks from 12 questions, 1 data dependency, critical path q02.s0 -> q02.s1.

## Profile `agent`: agent-like: 80 ms simulated think + 10/5 ms simulated resource hold

| Run | Makespan ms | Throughput tasks/s | Speedup | Efficiency | Karp-Flatt e | Utilization | Resource wait ms | Max running | Digest |
|---|---|---|---|---|---|---|---|---|---|
| inline | 1672.1 | 7.77 | 1.01 | 1.01 | - | 0.997 | 0.0 | 1 | `e3d39966d553` |
| dataflow N=1 | 1686.0 | 7.71 | 1.0 | 1.0 | - | 0.993 | 0.0 | 1 | `e3d39966d553` |
| dataflow N=2 | 870.3 | 14.94 | 1.94 | 0.97 | 0.032 | 0.954 | 27.6 | 2 | `e3d39966d553` |
| dataflow N=4 | 567.5 | 22.91 | 2.97 | 0.74 | 0.115 | 0.894 | 356.0 | 4 | `e3d39966d553` |
| dataflow N=8 | 426.3 | 30.5 | 3.95 | 0.49 | 0.146 | 0.741 | 889.8 | 8 | `e3d39966d553` |

Measured on the N=1 run: work 1674.0 ms, span (critical path) 238.4 ms, student_db held 326.5 ms. Upper bounds on speedup: work/span = **7.02**, work/student_db = **5.13**. Coordination overhead (dataflow N=1 minus inline) = 13.9 ms (1.07 ms per task).

## Profile `contended`: database-heavy: student_db held 40 ms (simulated) per query

| Run | Makespan ms | Throughput tasks/s | Speedup | Efficiency | Karp-Flatt e | Utilization | Resource wait ms | Max running | Digest |
|---|---|---|---|---|---|---|---|---|---|
| inline | 1003.7 | 12.95 | 1.09 | 1.09 | - | 0.998 | 0.0 | 1 | `e3d39966d553` |
| dataflow N=1 | 1089.8 | 11.93 | 1.0 | 1.0 | - | 0.989 | 0.0 | 1 | `e3d39966d553` |
| dataflow N=2 | 775.5 | 16.76 | 1.41 | 0.7 | 0.423 | 0.952 | 367.7 | 2 | `e3d39966d553` |
| dataflow N=4 | 629.0 | 20.67 | 1.73 | 0.43 | 0.436 | 0.832 | 1118.6 | 4 | `e3d39966d553` |
| dataflow N=8 | 600.7 | 21.64 | 1.81 | 0.23 | 0.487 | 0.625 | 1897.9 | 8 | `e3d39966d553` |

Measured on the N=1 run: work 1078.1 ms, span (critical path) 143.5 ms, student_db held 549.7 ms. Upper bounds on speedup: work/span = **7.51**, work/student_db = **1.96**. Coordination overhead (dataflow N=1 minus inline) = 86.1 ms (6.62 ms per task).

## Profile `real`: real work only (no simulated time)

| Run | Makespan ms | Throughput tasks/s | Speedup | Efficiency | Karp-Flatt e | Utilization | Resource wait ms | Max running | Digest |
|---|---|---|---|---|---|---|---|---|---|
| inline | 424.2 | 30.65 | 0.84 | 0.84 | - | 0.994 | 0.0 | 1 | `e3d39966d553` |
| dataflow N=1 | 357.9 | 36.32 | 1.0 | 1.0 | - | 0.98 | 0.0 | 1 | `e3d39966d553` |
| dataflow N=2 | 318.1 | 40.87 | 1.13 | 0.56 | 0.778 | 0.944 | 213.5 | 2 | `e3d39966d553` |
| dataflow N=4 | 280.3 | 46.38 | 1.28 | 0.32 | 0.711 | 0.834 | 513.0 | 4 | `e3d39966d553` |
| dataflow N=8 | 193.2 | 67.3 | 1.85 | 0.23 | 0.474 | 0.702 | 725.3 | 8 | `e3d39966d553` |

Measured on the N=1 run: work 350.8 ms, span (critical path) 67.1 ms, student_db held 172.6 ms. Upper bounds on speedup: work/span = **5.23**, work/student_db = **2.03**. Coordination overhead (dataflow N=1 minus inline) = -66.3 ms (-5.1 ms per task).

## LangGraph backend vs dataflow coordinator (agent profile)

| N | LangGraph makespan ms | Speedup | LangGraph / dataflow | Digest |
|---|---|---|---|---|
| 1 | 1583.2 | 1.06 | 0.94 | `e3d39966d553` |
| 2 | 864.7 | 1.95 | 0.99 | `e3d39966d553` |
| 4 | 608.9 | 2.77 | 1.07 | `e3d39966d553` |
| 8 | 480.4 | 3.51 | 1.13 | `e3d39966d553` |

## Weak scaling (agent profile, 4 tasks per worker)

| N | Tasks | Makespan ms | Weak efficiency T1/TN | student_db wait ms |
|---|---|---|---|---|
| 1 | 4 | 510.9 | 1.0 | 0.0 |
| 2 | 8 | 597.0 | 0.86 | 75.9 |
| 4 | 16 | 804.1 | 0.64 | 756.6 |
| 8 | 32 | 1147.4 | 0.45 | 3647.5 |

Charts: `diagrams/p17/strong_scaling.png`, `weak_scaling.png`, `gantt_dataflow_N1.png`, `gantt_dataflow_N4.png`, `gantt_langgraph_N4.png`, `gantt_contended_N4.png`. Analysis: `COORDINATION.md` section 4.
