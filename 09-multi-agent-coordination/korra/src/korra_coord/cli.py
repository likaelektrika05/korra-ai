"""
Filename: cli.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17 (Korra: Multi-Agent Coordination)

korra-coord: command line of the multi-agent coordinator (Docker entrypoint).

    plan        S1  decompose a job: task table, levels, dependencies, resources, critical path,
                    task_graph.png/.mmd and LangGraph's own Mermaid of the same graph
    run         S2-S4  run a job: coordination trace (branch timing, state updates), task table,
                    final joined state, invariants, digest. Options: --workers, --backend,
                    --policy, --timeout, --fault, --cancel-at, --unsafe, --q "question" ...
    scenarios   the required scenario matrix M01-M20 (writes evidence/coord_report.md/json)
    evaluate    S4  sequential vs concurrent measurements and charts (evidence/coord_eval.md)
    export-schemas  JSON Schemas of the coordination records (contracts/coord/)
    pipe ...    the Project 16 CLI unchanged (hazards, hazard-eval, validate, ask, legacy ...)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from korra_coord import contracts as cc
from korra_coord.engine import Coordinator, CoordConfig
from korra_coord.lg_backend import mermaid as lg_mermaid, run_langgraph
from korra_coord.scenarios import SCENARIOS, load_jobs, run_matrix
from korra_coord.taskgraph import GraphError, plan_job
from korra_react import guards

ROUTING_LOG = Path(os.getenv("ROUTING_LOG", "evidence/routing_log.jsonl"))
DIAG = Path("diagrams/p17")


def _questions(a) -> list[str]:
    return a.q if a.q else load_jobs()[a.job]


def _sim(a) -> dict:
    return {"database": a.sim_ms, "code": a.sim_ms}


def _faults(specs: list[str]) -> dict:
    """q02.s0:hold_ms=700   q03.s0:error=tool_failure,times=1   q00.s0:duplicate=1"""
    out = {}
    for s in specs or []:
        tid, _, kv = s.partition(":")
        f = out.setdefault(tid, {})
        for pair in kv.split(","):
            k, _, v = pair.partition("=")
            f[k] = (v if k == "error" else (v.lower() in ("1", "true") if k == "duplicate"
                                             else float(v)))
    return out


# ==================================================================== plan
def cmd_plan(a) -> int:
    jobs = load_jobs()
    try:
        g = plan_job(a.job_id, _questions(a), jobs["caller"], sim_ms=_sim(a))
    except GraphError as e:
        print(f"GRAPH REFUSED: {e.code}: {e.message}")
        return 1
    s = g.summary()
    print(f"JOB {g.job_id}: {s['questions']} questions -> {s['tasks']} agent tasks, "
          f"{s['edges']} data edge(s), {s['roots']} ready at start, "
          f"{s['independent_pairs']} independent task pairs")
    print("\nQUESTIONS (decoded by the Project 14 router):")
    for qp in g.questions:
        print(f"  q{qp.index:02d} {qp.decision.route:<10} {qp.decision.rule:<28} "
              f"{', '.join(qp.task_ids) or '(no task: ' + qp.decision.route + ')'}  | {qp.text[:60]}")
    print("\nTASKS (topological order):")
    print(f"  {'task':<8} {'agent':<9} {'operation':<18} {'level':>5} {'rank ms':>8}  "
          f"{'depends on':<10} {'operands from':<13} resources")
    for t in g.order:
        x = g.tasks[t]
        print(f"  {t:<8} {x.agent:<9} {x.operation:<18} {x.level:>5} {x.rank_ms:>8.1f}  "
              f"{','.join(x.depends_on) or '-':<10} {x.input_from or '-':<13} "
              f"{','.join(x.resources) or '-'}")
    print(f"\nLEVELS            : {s['levels']}")
    print(f"CRITICAL PATH     : {' -> '.join(s['critical_path'])} (est span {s['est_span_ms']} ms)")
    print(f"WORK / SPAN BOUND : {s['est_work_ms']} / {s['est_span_ms']} = "
          f"{s['max_speedup_work_over_span']}x (estimate; measured in `evaluate`)")
    print(f"SHARED RESOURCES  : {g.resources_used()}")
    DIAG.mkdir(parents=True, exist_ok=True)
    (DIAG / "task_graph.mmd").write_text(g.mermaid(), encoding="utf-8")
    (DIAG / "langgraph_fanout.mmd").write_text(lg_mermaid(g), encoding="utf-8")
    from korra_coord.charts import task_graph_png
    task_graph_png(g, DIAG / "task_graph.png")
    print(f"\nWrote {DIAG / 'task_graph.png'}, task_graph.mmd, langgraph_fanout.mmd")
    return 0


# ==================================================================== run
def _cfg(a) -> CoordConfig:
    return CoordConfig(max_workers=a.workers, backend=a.backend, failure_policy=a.policy,
                       task_timeout_s=a.timeout, retries=a.retries, sim_ms=_sim(a),
                       service_ms={"database": a.service_ms, "code": a.service_ms / 2},
                       faults=_faults(a.fault), cancel_at=a.cancel_at,
                       safe_state=not a.unsafe, jitter_ms=a.jitter_ms, seed=a.seed)


def print_run(run, trace: bool = True) -> None:
    m = run.metrics()
    print(f"JOB {run.graph.job_id}  backend {m['backend']}  workers {m['workers']}  "
          f"policy {run.cfg.failure_policy}  timeout {run.cfg.task_timeout_s} s")
    print(f"  simulated: think {run.cfg.sim_ms} ms, resource hold {run.cfg.service_ms} ms")
    if trace:
        print("\nCOORDINATION TRACE (t ms, event, task, worker, attempt, detail):")
        for e in run.events:
            if e.kind in ("pending",):
                continue
            print(f"  {e.t_ms:8.1f}  {e.kind:<18} {e.task_id or '':<8} {e.worker or '':<4} "
                  f"{e.attempt or '':<2} {e.detail[:90]}")
    print("\nTASK TABLE (owner = worker that ran the attempt that counted):")
    print(f"  {'task':<8} {'state':<10} {'owner':<5} {'att':>3} {'ready':>8} {'start':>8} "
          f"{'end':>8} {'wait':>6} {'commit':>7}  history")
    for t in run.graph.order:
        r = run.table[t]
        f = lambda v: f"{v:8.1f}" if v is not None else "       -"   # noqa: E731
        print(f"  {t:<8} {r.state:<10} {r.owner or '-':<5} {r.attempt:>3} {f(r.ready_ms)} "
              f"{f(r.started_ms)} {f(r.finished_ms)} {r.waited_ms:6.1f} "
              f"{('v' + str(r.commit_version)) if r.commit_version else '-':>7}  "
              f"{' > '.join(r.history)}" + (f"  [{r.error_code}]" if r.error_code else ""))
    hz = run.env.hu.events
    if hz:
        print(f"\nHAZARDS (Project 16 hazard unit, {len(hz)}):")
        for h in hz:
            print(f"  {h.hazard_id} {h.hazard_class:<10} {h.kind:<20} {h.work_item or '':<12} "
                  f"{h.resource or h.other or '':<14} -> {h.resolution:<15} {h.cost_ms:7.1f} ms  "
                  f"{h.note[:50]}")
    agg = run.aggregate
    print(f"\nFINAL JOINED STATE: status {agg.status}")
    for x in agg.answers:
        print(f"  q{x['question']:02d} {x['status']:<20} {guards.redact(x['answer'])[:150]}")
    print("  shared state counters:", agg.shared_state["counters"])
    print(f"  facts: {len(agg.shared_state['facts'])} keys, e.g. "
          + "; ".join(f"{k}={v}" for k, v in list(agg.shared_state["facts"].items())[:3]))
    if run.env.bb.conflicts:
        print(f"  reducer decisions: {len(run.env.bb.conflicts)} conflicting updates, e.g. "
              f"{run.env.bb.conflicts[0]}")
    print(f"\nMETRICS: makespan {m['makespan_ms']} ms, throughput {m['throughput_tps']} tasks/s, "
          f"max running {m['max_concurrency']}/{m['workers']}, utilization {m['utilization']}, "
          f"resource wait {m['resource_wait_ms']} ms, blackboard lock wait {m['bb_lock_wait_ms']} ms")
    print(f"  per worker busy ms: {m['per_worker_busy_ms']}")
    print("\nINVARIANTS:")
    for k, (ok, d) in run.invariants.items():
        print(f"  {'ok ' if ok else 'BAD'} {k}: {d}")
    print(f"\nDIGEST {agg.digest}")


def log_job(run) -> None:
    """The join (single owner) appends ONE line per job, holding routing_log (capacity 1)."""
    m = run.metrics()
    line = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "job_id": run.graph.job_id, "backend": m["backend"], "workers": m["workers"],
            "status": run.aggregate.status, "digest": run.aggregate.digest[:16],
            "tasks": run.aggregate.tasks,
            "routes": [f"q{x['question']:02d}:{x['route']}/{x['status']}" for x in run.aggregate.answers],
            "hazards": len(run.env.hu.events), "makespan_ms": m["makespan_ms"],
            "invariants_ok": m["invariants_ok"]}
    with run.env.res.claim(["routing_log"], run.graph.job_id, "join"):
        ROUTING_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ROUTING_LOG.open("a", encoding="utf-8") as fh:
            fh.write(guards.redact(json.dumps(line, sort_keys=True)) + "\n")


def cmd_run(a) -> int:
    jobs = load_jobs()
    g = plan_job(a.job_id, _questions(a), jobs["caller"], sim_ms=_sim(a))
    cfg = _cfg(a)
    run = run_langgraph(g, cfg) if a.backend == "langgraph" else Coordinator(g, cfg).run()
    print_run(run, trace=not a.no_trace)
    log_job(run)
    if a.gantt:
        from korra_coord.charts import gantt_png
        gantt_png(run, DIAG / a.gantt, f"{g.job_id} {a.backend} N={a.workers}")
        print(f"Wrote {DIAG / a.gantt}")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps({
            "config": cfg.describe(), "metrics": run.metrics(),
            "tasks": {t: r.model_dump(mode="json", exclude={"result"}) for t, r in run.table.items()},
            "events": [e.model_dump() for e in run.events],
            "hazards": [h.model_dump() for h in run.env.hu.events],
            "aggregate": run.aggregate.model_dump(mode="json"),
            "invariants": {k: {"ok": ok, "detail": d} for k, (ok, d) in run.invariants.items()},
        }, indent=2, default=str), encoding="utf-8")
        print(f"Wrote {a.json}")
    return 0 if all(ok for ok, _ in run.invariants.values()) else 1


# ==================================================================== scenarios
def cmd_scenarios(a) -> int:
    only = [x.strip() for x in a.only.split(",")] if a.only else None
    print(f"Project 17 coordination scenarios ({a.repeat} run(s) each)")
    print("-" * 78)
    res = run_matrix(only, a.repeat, a.verbose)
    n_ok = sum(r["passed"] for r in res.values())
    print("-" * 78)
    print(f"RESULT: {n_ok}/{len(res)} scenarios passed")
    out = Path("evidence")
    out.mkdir(parents=True, exist_ok=True)
    if not only:
        (out / "coord_results.json").write_text(json.dumps(res, indent=2, default=str), encoding="utf-8")
        L = ["# Project 17 coordination scenario matrix", "",
             f"{n_ok}/{len(res)} passed, {a.repeat} run(s) each "
             f"({datetime.now(timezone.utc).isoformat(timespec='seconds')}).", "",
             "| Id | Section | Scenario | Result | Evidence (last run) |", "|---|---|---|---|---|"]
        for i, r in res.items():
            ev = "<br>".join(f"{'✔' if ok else '✘'} {n}" + (f": {d[:110]}" if d else "")
                             for n, ok, d in r["runs"][-1]["checks"])
            L.append(f"| {i} | {r['section']} | {r['title']} | {'PASS' if r['passed'] else 'FAIL'} "
                     f"| {ev.replace('|', '/')} |")
        (out / "coord_report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
        print("Wrote evidence/coord_report.md, evidence/coord_results.json")
    return 0 if n_ok == len(res) else 1


def cmd_evaluate(a) -> int:
    from korra_coord.evaluate import evaluate
    evaluate(repeat=a.repeat)
    return 0


def cmd_export(a) -> int:
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name in ("TaskSpec", "TaskMessage", "ResultMessage", "TaskRecord", "CoordEvent",
                 "JobAggregate", "QuestionPlan"):
        (out / f"{name}.schema.json").write_text(
            json.dumps(getattr(cc, name).model_json_schema(), indent=2), encoding="utf-8")
        print(f"wrote {out / (name + '.schema.json')}")
    (out / "task_states.json").write_text(json.dumps({"states": list(cc.ALLOWED),
                                                      "allowed": cc.ALLOWED,
                                                      "terminal": list(cc.TERMINAL)}, indent=2))
    print(f"wrote {out / 'task_states.json'}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="korra-coord", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def job_args(s):
        s.add_argument("--job", default="standard", help="job name in tests/coord_jobs.json")
        s.add_argument("--q", action="append", help="a question (repeat for a custom job)")
        s.add_argument("--job-id", default="J-STD")
        s.add_argument("--sim-ms", type=float, default=30.0,
                       help="SIMULATED agent think time per task (ms)")
    s = sub.add_parser("plan"); job_args(s); s.set_defaults(fn=cmd_plan)
    s = sub.add_parser("run"); job_args(s)
    s.add_argument("--workers", type=int, default=4)
    s.add_argument("--backend", choices=["dataflow", "inline", "langgraph"], default="dataflow")
    s.add_argument("--policy", choices=["isolate", "fail_fast"], default="isolate")
    s.add_argument("--timeout", type=float, default=10.0, help="task timeout (s)")
    s.add_argument("--retries", type=int, default=1)
    s.add_argument("--service-ms", type=float, default=8.0,
                   help="SIMULATED database resource hold (code = half)")
    s.add_argument("--fault", action="append", help="tid:key=val[,key=val] (tests/demo only)")
    s.add_argument("--cancel-at", default=None, help='e.g. "started:q04.s0"')
    s.add_argument("--unsafe", action="store_true", help="racy counters (demo of lost updates)")
    s.add_argument("--jitter-ms", type=float, default=0.0)
    s.add_argument("--seed", type=int, default=None)
    s.add_argument("--no-trace", action="store_true")
    s.add_argument("--gantt", default=None, help="file name in diagrams/p17")
    s.add_argument("--json", default=None)
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("scenarios")
    s.add_argument("--only", default=None, help="comma list, e.g. M10,M11")
    s.add_argument("--repeat", type=int, default=1)
    s.add_argument("--verbose", action="store_true")
    s.set_defaults(fn=cmd_scenarios)
    s = sub.add_parser("evaluate"); s.add_argument("--repeat", type=int, default=3)
    s.set_defaults(fn=cmd_evaluate)
    s = sub.add_parser("export-schemas"); s.add_argument("--out", default="contracts/coord")
    s.set_defaults(fn=cmd_export)
    s = sub.add_parser("pipe", help="Project 16 CLI"); s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=lambda a: __import__("korra_pipeline.cli", fromlist=["main"]).main(a.rest))
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
