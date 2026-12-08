# Sequential vs overlapped pipeline (measured)

## SIMULATED stage time: 50 ms simulated service time per stage + real agent work

| mode | requests | makespan ms | throughput req/s | mean latency ms | min | max | student_db conflicts | queue stalls |
|---|---|---|---|---|---|---|---|---|
| sequential | 10 | 2885 | 3.47 | 288 | 160 | 363 | 0 | 0 |
| overlapped | 10 | 853 | 11.73 | 534 | 296 | 683 | 3 | 2 |

- throughput speedup: **3.38x**; mean latency overlapped / sequential: **1.85x**
- ideal pipelined speedup from the measured stage averages: 2.81x
- identical answers in both modes: True
- timing diagram: `diagrams/pipeline_timing_simulated.png`

```
[sequential]
one column = 29 ms   I=intake C=classify D=dispatch P=process S=synthesize  .=waiting in a queue  lower case = skipped (bubble)
request         |0    1    2    3    4    5    6    7    8    9    0    1    2    3    4    5    6    7    8    9    0
Q-000-df8fc7b1  |ICCDDPPPSS.                                                                                          | answered
Q-001-fb15b394  |          ICCDDPPPSS.                                                                                | answered
Q-002-b4148ec9  |                    IICCDPPPPPPSS.                                                                   | answered
Q-003-597bffbc  |                                 IICDDPPPSS.                                                         | answered
Q-004-aa1c0f11  |                                           ICCDDPPSS.                                                | answered
Q-005-b45a68ac  |                                                    IICCDDPPSS.                                      | answered
Q-006-396850ea  |                                                              ICCDDPPPPPSS.                          | answered
Q-007-10b8fab7  |                                                                          IICSS.                     | refused
Q-008-7fb8cf06  |                                                                               IICCDDPPPSS.          | answered
Q-009-7115339c  |                                                                                          IICDDPPSSS.| answered

[overlapped]
one column = 20 ms   I=intake C=classify D=dispatch P=process S=synthesize  .=waiting in a queue  lower case = skipped (bubble)
request         |0    1    2    3    4    5    6    7    8  
Q-000-66e3ce56  |IICCCDDPPPPPSS.                            | answered
Q-001-282e71e8  |  IIICCDDDPPPPPSS.                         | answered
Q-002-ea26348e  |     IICCCDDDPPPPPPSSS.                    | answered
Q-003-e8856b7b  |       IIICC.DDPPPP...SSS.                 | answered
Q-004-06de6a29  |          IICCCDDD.PPP...SSS.              | answered
Q-005-3ecacaa1  |            IIICCCDDPPP.....SSS.           | answered
Q-006-a95708c2  |               II.CCDDDPPPPPP.....SS.      | answered
Q-007-0a8322e2  |                 IIICCCp.......SSS.        | refused
Q-008-fd092295  |                    II.CCDDDPPPPP...SSS.   | answered
Q-009-f645f188  |                      IIICCCDDPPPPPP...SSS.| answered
```

## REAL stage time: real agent work only (no simulated time)

| mode | requests | makespan ms | throughput req/s | mean latency ms | min | max | student_db conflicts | queue stalls |
|---|---|---|---|---|---|---|---|---|
| sequential | 10 | 211 | 47.4 | 21 | 16 | 29 | 0 | 0 |
| overlapped | 10 | 173 | 57.85 | 99 | 29 | 171 | 2 | 17 |

- throughput speedup: **1.22x**; mean latency overlapped / sequential: **4.68x**
- ideal pipelined speedup from the measured stage averages: 1.33x
- identical answers in both modes: True
- timing diagram: `diagrams/pipeline_timing_real.png`

```
[sequential]
one column = 20 ms   I=intake C=classify D=dispatch P=process S=synthesize  .=waiting in a queue  lower case = skipped (bubble)
request         |0    1    2
Q-000-2b482b30  |S          | answered
Q-001-11de865b  |PPS        | answered
Q-002-e41e603c  |  PS       | answered
Q-003-f15bbe40  |   PS      | answered
Q-004-92751a45  |    S.     | answered
Q-005-ae9b770c  |     S.    | answered
Q-006-e40dc970  |      PS   | answered
Q-007-d2246f64  |       S.  | refused
Q-008-34cef152  |        PS | answered
Q-009-fc350658  |         PS| answered

[overlapped]
one column = 20 ms   I=intake C=classify D=dispatch P=process S=synthesize  .=waiting in a queue  lower case = skipped (bubble)
request         |0    1   
Q-000-8a0cf055  |PS       | answered
Q-001-42898b5e  |PS.      | answered
Q-002-8540bcf7  |DPS.     | answered
Q-003-e8639631  |DP.S     | answered
Q-004-7c5df6bc  |D.P.S.   | answered
Q-005-9046a2c8  |CDPS.    | answered
Q-006-42d4f28d  |CD.PPP.S.| answered
Q-007-3612a7b0  |C.dp.S.  | refused
Q-008-d2cbf407  |ICDP..S. | answered
Q-009-377f411e  |IC.DP..S | answered
```
