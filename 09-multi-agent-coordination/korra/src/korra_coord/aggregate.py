"""
Filename: aggregate.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17, Section 4 (result aggregation)

THE JOIN: combine the results of a job into ONE final answer, identical no matter
in which order the agents finished.

Rules that make the aggregate deterministic:
  1. The join runs once, after EVERY task is terminal (barrier). It is the only code
     that writes the final result (single owner, like S5 in Projects 15/16).
  2. Results are read by TASK ID, never by arrival order: questions in index order,
     the steps of a question in plan-step order. Each question's answer is composed
     by the Project 14 compose_answer() exactly as in the one-question pipeline.
  3. The shared state is taken from the blackboard, whose reducer is order-independent
     (blackboard.py rule 3); keys and fields are sorted.
  4. Timing values (elapsed_ms, timestamps, worker names) are NOT part of the aggregate:
     they legitimately change from run to run.
  5. digest = sha256 of the canonical JSON (sorted keys) of the aggregate. Equal digests
     across runs, worker counts and backends prove the result does not depend on
     completion order.

Partial failure and timeout are reported EXPLICITLY:
  * a question whose tasks did not all succeed gets status "incomplete" with the list
    of tasks and why (failed / timed_out / skipped: dependency_failed / cancelled);
    the steps that did finish are still reported (as Project 15's `incomplete`)
  * job status: complete (every task succeeded), partial (some did not), cancelled
"""

from __future__ import annotations

import hashlib
import json

from korra_coord.contracts import JobAggregate
from korra_multipath.formatting import compose_answer, describe


def aggregate(graph, table: dict, bb, cancelled: bool) -> JobAggregate:
    answers = []
    for qp in graph.questions:
        d = qp.decision.model_dump(mode="json")
        tasks = {t: table[t].state for t in qp.task_ids}
        done = [table[t].result for t in qp.task_ids
                if table[t].state == "succeeded" and table[t].result is not None]
        missing = [t for t in qp.task_ids if table[t].state != "succeeded"]
        if missing:
            why = "; ".join(f"{t} {table[t].state}"
                            + (f" ({table[t].error_code})" if table[t].error_code else "")
                            for t in missing)
            partial = " || ".join(describe(r) for r in done)
            status, reason = "incomplete", table[missing[0]].error_code or table[missing[0]].state
            text = f"Not every step finished: {why}." + (f" Finished steps: {partial}" if partial else "")
        else:
            status, text, reason = compose_answer(d, done)
        answers.append({"question": qp.index, "text": qp.text, "route": qp.decision.route,
                        "rule": qp.decision.rule, "status": status, "reason_code": reason,
                        "answer": text[:3000], "tasks": tasks})
    states = {t: table[t].state for t in sorted(table)}
    pick = lambda s: sorted(t for t, v in states.items() if v == s)   # noqa: E731
    if cancelled:
        status = "cancelled"
    elif all(v == "succeeded" for v in states.values()):
        status = "complete"
    else:
        status = "partial"
    agg = JobAggregate(job_id=graph.job_id, status=status, answers=answers, tasks=states,
                       failed=pick("failed"), timed_out=pick("timed_out"),
                       skipped=pick("skipped"), cancelled=pick("cancelled"),
                       shared_state=bb.snapshot())
    agg.digest = digest(agg)
    return agg


def canonical(agg: JobAggregate) -> str:
    data = agg.model_dump(mode="json", exclude={"digest"})
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(agg: JobAggregate) -> str:
    return hashlib.sha256(canonical(agg).encode()).hexdigest()
