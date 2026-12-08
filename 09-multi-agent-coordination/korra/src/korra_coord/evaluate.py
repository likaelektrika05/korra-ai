"""
Filename: evaluate.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17, Section 4 (performance evaluation)

Sequential vs concurrent execution of the SAME job, measured, repeated, median taken.

PROFILES (what one agent task costs). The simulated times are labelled everywhere:
  agent      think 80 ms SIMULATED (a model call) + resource hold db 10 / code 5 ms SIMULATED
             + the real agent work (PostgreSQL query, C tool, AST parse)
  contended  think 20 ms SIMULATED, database hold 40 ms SIMULATED: student_db (capacity 1)
             becomes the serial part
  real       no simulated time at all: only the real agent work (a few ms per task)

RUNS
  inline      one thread, no queues, no messages (the plain sequential program)
  dataflow N  the coordinator with N agent workers, N = 1, 2, 4, 8
  langgraph N the same tasks as a LangGraph StateGraph with max_concurrency N
  weak        the job grows with N (N copies of a 3-question unit, 4 tasks each)

MEASURES
  makespan, throughput (tasks/s), speedup S = T(dataflow, 1) / T(N), efficiency E = S / N,
  worker utilization (busy / (N x makespan)), resource wait, Karp-Flatt serial fraction
  e = (1/S - 1/N) / (1 - 1/N), coordination overhead = T(dataflow, 1) - T(inline),
  and two upper bounds from the measured N=1 run:
      work / span           span = the longest dependency chain (critical path)
      work / serial-resource time   time student_db (capacity 1) is held: no N can beat it
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

from korra_coord.charts import gantt_png, scaling_png, task_graph_png
from korra_coord.engine import Coordinator, CoordConfig
from korra_coord.lg_backend import run_langgraph
from korra_coord.scenarios import load_jobs
from korra_coord.taskgraph import plan_job

PROFILES = {
    "agent": {"sim": {"database": 80.0, "code": 80.0}, "svc": {"database": 10.0, "code": 5.0},
              "label": "agent-like: 80 ms simulated think + 10/5 ms simulated resource hold"},
    "contended": {"sim": {"database": 20.0, "code": 20.0}, "svc": {"database": 40.0, "code": 5.0},
                  "label": "database-heavy: student_db held 40 ms (simulated) per query"},
    "real": {"sim": {"database": 0.0, "code": 0.0}, "svc": {"database": 0.0, "code": 0.0},
             "label": "real work only (no simulated time)"},
}
NS = (1, 2, 4, 8)


def _run(questions, prof, backend="dataflow", n=1, job_id="J-EVAL"):
    jobs = load_jobs()
    p = PROFILES[prof]
    g = plan_job(job_id, questions, jobs["caller"], sim_ms=p["sim"])
    cfg = CoordConfig(max_workers=n, backend=backend, sim_ms=p["sim"], service_ms=p["svc"])
    return run_langgraph(g, cfg) if backend == "langgraph" else Coordinator(g, cfg).run()


def _median(questions, prof, backend, n, repeat, job_id="J-EVAL"):
    runs = [_run(questions, prof, backend, n, job_id) for _ in range(repeat)]
    runs.sort(key=lambda r: r.makespan_ms)
    mid = runs[len(runs) // 2]
    m = mid.metrics()
    m["makespan_runs_ms"] = [round(r.makespan_ms, 1) for r in runs]
    m["digests"] = sorted({r.aggregate.digest[:12] for r in runs})
    return mid, m


def _bounds(run) -> dict:
    """work, span and serial-resource time measured on a run (normally N = 1)."""
    busy = {t: e - s for s, e, t, _ in run.intervals()}
    work = sum(busy.values())
    g = run.graph
    longest = {}                             # longest chain of measured task times
    for t in g.order:
        longest[t] = busy.get(t, 0.0) + max((longest[d] for d in g.tasks[t].depends_on), default=0.0)
    span = max(longest.values(), default=0.0)
    db_hold = sum((r.released_ms - r.claimed_ms) for t, r in run.table.items()
                  if r.claimed_ms is not None and "student_db" in g.tasks[t].resources)
    return {"work_ms": round(work, 1), "span_ms": round(span, 1),
            "student_db_serial_ms": round(db_hold, 1),
            "bound_work_over_span": round(work / span, 2) if span else 0.0,
            "bound_work_over_db": round(work / db_hold, 2) if db_hold else float("inf")}


def evaluate(repeat: int = 3, out_dir: Path = Path("evidence"),
             diag_dir: Path = Path("diagrams/p17"), printer=print) -> dict:
    jobs = load_jobs()
    std = jobs["standard"]
    report = {"repeat": repeat, "profiles": {}, "weak": {}, "langgraph": {}}
    g0 = plan_job("J-EVAL", std, jobs["caller"], sim_ms=PROFILES["agent"]["sim"])
    task_graph_png(g0, diag_dir / "task_graph.png")
    (diag_dir / "task_graph.mmd").write_text(g0.mermaid(), encoding="utf-8")
    report["graph"] = g0.summary()
    for prof in PROFILES:
        printer(f"== profile {prof}: {PROFILES[prof]['label']}")
        rows = {}
        _run(std, prof, "dataflow", 2)                  # warm-up (DB connection, C tool, imports)
        inline_run, rows["inline"] = _median(std, prof, "inline", 1, repeat)
        for n in NS:
            run, rows[f"dataflow N={n}"] = _median(std, prof, "dataflow", n, repeat)
            if n == 1:
                base_run = run
            if prof == "agent" and n == 4:
                gantt_png(run, diag_dir / "gantt_dataflow_N4.png", "Dataflow coordinator, N=4, agent profile")
            if prof == "agent" and n == 1:
                gantt_png(run, diag_dir / "gantt_dataflow_N1.png", "Sequential (N=1), agent profile")
            if prof == "contended" and n == 4:
                gantt_png(run, diag_dir / "gantt_contended_N4.png",
                          "Contended profile, N=4 (student_db is the serial part)")
        t1 = rows["dataflow N=1"]["makespan_ms"]
        for k, m in rows.items():
            n = m["workers"]
            s = t1 / m["makespan_ms"] if m["makespan_ms"] else 0.0
            m["speedup"] = round(s, 2)
            m["efficiency"] = round(s / n, 2)
            m["karp_flatt"] = round((1 / s - 1 / n) / (1 - 1 / n), 3) if n > 1 and s else None
            printer(f"   {k:16s} makespan {m['makespan_ms']:8.1f} ms  speedup {s:5.2f}  "
                    f"eff {s / n:4.2f}  util {m['utilization']:.2f}  wait {m['resource_wait_ms']:7.1f} ms"
                    f"  digest {m['digests']}")
        b = _bounds(base_run)
        b["coordination_overhead_ms"] = round(t1 - rows["inline"]["makespan_ms"], 1)
        b["overhead_per_task_ms"] = round(b["coordination_overhead_ms"] / len(base_run.table), 2)
        report["profiles"][prof] = {"label": PROFILES[prof]["label"], "rows": rows, "bounds": b}
        printer(f"   bounds: {b}")
    printer("== LangGraph backend (super-step scheduling), agent profile")
    for n in NS:
        run, m = _median(std, "agent", "langgraph", n, repeat)
        df = report["profiles"]["agent"]["rows"][f"dataflow N={n}"]["makespan_ms"]
        m["speedup"] = round(report["profiles"]["agent"]["rows"]["dataflow N=1"]["makespan_ms"]
                             / m["makespan_ms"], 2)
        m["vs_dataflow"] = round(m["makespan_ms"] / df, 2)
        report["langgraph"][f"N={n}"] = m
        if n == 4:
            gantt_png(run, diag_dir / "gantt_langgraph_N4.png", "LangGraph backend, max_concurrency 4")
        printer(f"   langgraph N={n}: {m['makespan_ms']:.1f} ms (dataflow {df:.1f} ms) "
                f"speedup {m['speedup']}  digest {m['digests']}")
    printer("== weak scaling (job grows with N), agent profile")
    unit = jobs["weak_scaling_unit"]
    for n in NS:
        _, m = _median(unit * n, "agent", "dataflow", n, repeat, job_id=f"J-WEAK{n}")
        report["weak"][f"N={n}"] = m
    w1 = report["weak"]["N=1"]["makespan_ms"]
    for n in NS:
        m = report["weak"][f"N={n}"]
        m["weak_efficiency"] = round(w1 / m["makespan_ms"], 2)
        printer(f"   N={n}: {m['tasks']} tasks, {m['makespan_ms']:.1f} ms, weak efficiency "
                f"{m['weak_efficiency']}, student_db wait {m['resource_wait_ms']} ms")
    # ---- charts
    series = {f"dataflow, {p}": [(r["workers"], r["speedup"]) for k, r in
                                 report["profiles"][p]["rows"].items() if k.startswith("dataflow")]
              for p in PROFILES}
    series["langgraph, agent"] = [(int(k[2:]), m["speedup"]) for k, m in report["langgraph"].items()]
    ab = report["profiles"]["agent"]["bounds"]
    cb = report["profiles"]["contended"]["bounds"]
    scaling_png(series, {"agent work/span": ab["bound_work_over_span"],
                         "contended work/student_db": cb["bound_work_over_db"]},
                diag_dir / "strong_scaling.png",
                f"Strong scaling: standard job ({len(base_run.table)} tasks), median of {repeat}",
                "speedup vs dataflow N=1")
    scaling_png({"weak efficiency (agent)": [(int(k[2:]), m["weak_efficiency"])
                                             for k, m in report["weak"].items()]}, {},
                diag_dir / "weak_scaling.png",
                "Weak scaling: 4 tasks per worker (3 questions x N)", "T(1) / T(N)", ideal="flat")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "coord_eval.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    (out_dir / "coord_eval.md").write_text(render_md(report), encoding="utf-8")
    printer(f"Wrote {out_dir / 'coord_eval.md'}, {out_dir / 'coord_eval.json'}, charts in {diag_dir}")
    return report


def render_md(rep: dict) -> str:
    L = ["# Project 17: sequential vs concurrent execution (measured)", "",
         f"Median of {rep['repeat']} runs per row. Simulated times are labelled in each profile. "
         f"Speedup is relative to the coordinator with one worker (dataflow N=1).", "",
         f"Job: {rep['graph']['tasks']} agent tasks from {rep['graph']['questions']} questions, "
         f"{rep['graph']['edges']} data dependency, critical path "
         f"{' -> '.join(rep['graph']['critical_path'])}.", ""]
    for prof, p in rep["profiles"].items():
        b = p["bounds"]
        L += [f"## Profile `{prof}`: {p['label']}", "",
              "| Run | Makespan ms | Throughput tasks/s | Speedup | Efficiency | Karp-Flatt e | "
              "Utilization | Resource wait ms | Max running | Digest |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for k, m in p["rows"].items():
            L.append(f"| {k} | {m['makespan_ms']} | {m['throughput_tps']} | {m['speedup']} | "
                     f"{m['efficiency']} | {m['karp_flatt'] if m['karp_flatt'] is not None else '-'} | "
                     f"{m['utilization']} | {m['resource_wait_ms']} | {m['max_concurrency']} | "
                     f"`{m['digests'][0]}` |")
        L += ["", f"Measured on the N=1 run: work {b['work_ms']} ms, span (critical path) "
                  f"{b['span_ms']} ms, student_db held {b['student_db_serial_ms']} ms. "
                  f"Upper bounds on speedup: work/span = **{b['bound_work_over_span']}**, "
                  f"work/student_db = **{b['bound_work_over_db']}**. Coordination overhead "
                  f"(dataflow N=1 minus inline) = {b['coordination_overhead_ms']} ms "
                  f"({b['overhead_per_task_ms']} ms per task).", ""]
    L += ["## LangGraph backend vs dataflow coordinator (agent profile)", "",
          "| N | LangGraph makespan ms | Speedup | LangGraph / dataflow | Digest |", "|---|---|---|---|---|"]
    for k, m in rep["langgraph"].items():
        L.append(f"| {k[2:]} | {m['makespan_ms']} | {m['speedup']} | {m['vs_dataflow']} | `{m['digests'][0]}` |")
    L += ["", "## Weak scaling (agent profile, 4 tasks per worker)", "",
          "| N | Tasks | Makespan ms | Weak efficiency T1/TN | student_db wait ms |", "|---|---|---|---|---|"]
    for k, m in rep["weak"].items():
        L.append(f"| {k[2:]} | {m['tasks']} | {m['makespan_ms']} | {m['weak_efficiency']} | "
                 f"{m['resource_wait_ms']} |")
    L += ["", "Charts: `diagrams/p17/strong_scaling.png`, `weak_scaling.png`, "
              "`gantt_dataflow_N1.png`, `gantt_dataflow_N4.png`, `gantt_langgraph_N4.png`, "
              "`gantt_contended_N4.png`. Analysis: `COORDINATION.md` section 4.", ""]
    return "\n".join(L)
