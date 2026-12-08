"""
Filename: lg_backend.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17 (LangGraph fan-out / fan-in backend)

The same task graph executed as a LangGraph StateGraph, so the coordination can be
compared with LangGraph's own parallel execution model.

    START --> every root task node (fan-out: they run in the same super-step)
    producer --> consumer         a single edge
    [all sinks] --> join --> END  a WAITING edge: join runs once, after every sink (fan-in)

  * Each node runs ONE agent task through the same execute() as the dataflow
    coordinator (same Project 16 arbiter, same blackboard commit point).
  * The graph state has one channel, `results`, with a write-once REDUCER: each node
    writes only its own key (ownership); a second write to an existing key is refused.
  * max_concurrency (config) bounds how many nodes run at once (LangGraph's executor).
  * LangGraph runs in SUPER-STEPS (bulk-synchronous): all nodes triggered in step k
    run, then a barrier, then step k+1. A consumer can only start at the next
    super-step, after EVERY node of the current step finished, even unrelated slow
    ones. The dataflow coordinator starts a consumer as soon as ITS producer commits.
    Section 4 measures this difference.
  * Not covered here (documented limitation): per-task timeout, retries and job
    cancellation. They are provided by the dataflow coordinator.
"""

from __future__ import annotations

import time
from typing import Annotated

from typing_extensions import TypedDict

from korra_coord.blackboard import TaskToken
from korra_coord.contracts import TaskMessage
from korra_coord.engine import Coordinator, CoordConfig, JobRun, OK_STATUSES, execute


def write_once(left: dict, right: dict) -> dict:
    """Reducer of the `results` channel: union of disjoint keys; never overwrite."""
    out = dict(left or {})
    for k, v in (right or {}).items():
        if k not in out:
            out[k] = v
    return out


class LGState(TypedDict):
    results: Annotated[dict, write_once]


def _node_name(tid: str) -> str:
    return tid.replace(".", "_")


def run_langgraph(graph, cfg: CoordConfig) -> JobRun:
    from langgraph.graph import END, START, StateGraph

    c = Coordinator(graph, cfg)                    # reuse its table, env and invariants
    env = c.env
    seq = {"n": 0}

    def make_node(tid: str):
        spec = graph.tasks[tid]

        def node(state: LGState) -> dict:
            rec = c.table[tid]
            for d in spec.depends_on:              # producers ran in an earlier super-step
                r = state["results"].get(d, {})
                if r.get("state") != "succeeded" or r.get("status") != "success":
                    with lock:                     # the table has one writer at a time
                        rec.error_code, rec.note = "dependency_failed", f"{d} {r.get('state')}"
                        c.move(tid, "skipped", rec.note)
                        hz = c.data_hazards.pop(tid, None)
                        if hz is not None:
                            env.hu.resolve(hz, "squash_consumer", note=rec.note)
                    return {"results": {tid: {"state": "skipped"}}}
            with lock:
                params = c._params(tid)
                n = seq["n"]
                seq["n"] += 1
                rec.attempt = 1
                rec.dispatched_ms = env.now()
                c.move(tid, "running", f"LangGraph node, dispatch #{n}")
            token = TaskToken(tid, 1)
            c.tokens[tid] = token
            m = execute(env, TaskMessage(task_id=tid, attempt=1, params=params, dispatch_seq=n),
                        token, f"lg:{_node_name(tid)}")
            with lock:
                c.attempts.append((m.started_ms, m.finished_ms, tid, "lg", 1))
                c.ev("started", tid, "lg", 1, "LangGraph node")
                rec.started_ms, rec.finished_ms = m.started_ms, m.finished_ms
                rec.claimed_ms, rec.released_ms, rec.waited_ms = m.claimed_ms, m.released_ms, m.waited_ms
                if m.outcome == "result" and m.result.status in OK_STATUSES:
                    rec.result, rec.committed_ms = m.result, env.now()
                    rec.commit_version = m.commit_version
                    c.commit_count[tid] += 1
                    c.move(tid, "succeeded", f"{m.result.status}; committed v{m.commit_version}")
                    hz = c.data_hazards.pop(tid, None)
                    if hz is not None:
                        env.hu.resolve(hz, "forward", note="producer committed in an earlier super-step")
                    return {"results": {tid: {"state": "succeeded", "status": m.result.status}}}
                rec.result = m.result
                rec.error_code = (m.result.error.code if m.result and m.result.error else m.outcome)
                c.move(tid, "failed", rec.error_code)
                return {"results": {tid: {"state": "failed", "status": "error"}}}
        return node

    import threading
    lock = threading.Lock()
    b = StateGraph(LGState)
    for tid in graph.order:
        b.add_node(_node_name(tid), make_node(tid))
    b.add_node("join", lambda state: {})
    sinks = []
    for tid in graph.order:
        spec = graph.tasks[tid]
        if not spec.depends_on:
            b.add_edge(START, _node_name(tid))
        elif len(spec.depends_on) == 1:
            b.add_edge(_node_name(spec.depends_on[0]), _node_name(tid))
        else:
            b.add_edge([_node_name(d) for d in spec.depends_on], _node_name(tid))
        if not graph.consumers[tid]:
            sinks.append(_node_name(tid))
    if sinks:
        b.add_edge(sinks, "join")
    else:
        b.add_edge(START, "join")
    b.add_edge("join", END)
    app = b.compile()
    c.app = app

    env.reset_clock()
    t0 = time.perf_counter()
    c.ev("job_start", detail=f"{len(graph.tasks)} tasks, LangGraph max_concurrency "
                             f"{cfg.max_workers}")
    for tid in graph.order:
        spec = graph.tasks[tid]
        if spec.input_from:
            c.data_hazards[tid] = env.hu.detect("data", "raw_pending_producer", graph.job_id,
                                                "coordinate", work_item=tid, other=spec.input_from,
                                                note=f"{tid} needs {spec.input_from}'s result")
    for tid in graph.order:                         # LangGraph decides readiness itself;
        c.table[tid].ready_ms = 0.0                 # the table mirrors it for the trace
        c.table[tid].state = "ready"
        c.table[tid].history.append("ready")
    app.invoke({"results": {}}, config={"max_concurrency": cfg.max_workers})
    c.makespan_ms = (time.perf_counter() - t0) * 1000
    for tid, h in list(c.data_hazards.items()):
        env.hu.resolve(h, "squash_consumer", note="producer did not succeed")
    c.data_hazards.clear()
    c.ev("join", detail="LangGraph join node reached")
    env.res.wait_idle(2.0)
    return JobRun(c)


def mermaid(graph) -> str:
    """LangGraph's own rendering of the compiled graph (Mermaid)."""
    from langgraph.graph import END, START, StateGraph
    b = StateGraph(LGState)
    for tid in graph.order:
        b.add_node(_node_name(tid), lambda s: {})
    b.add_node("join", lambda s: {})
    sinks = []
    for tid in graph.order:
        spec = graph.tasks[tid]
        if not spec.depends_on:
            b.add_edge(START, _node_name(tid))
        else:
            b.add_edge(_node_name(spec.depends_on[0]) if len(spec.depends_on) == 1
                       else [_node_name(d) for d in spec.depends_on], _node_name(tid))
        if not graph.consumers[tid]:
            sinks.append(_node_name(tid))
    b.add_edge(sinks, "join")
    b.add_edge("join", END)
    return b.compile().get_graph().draw_mermaid()
