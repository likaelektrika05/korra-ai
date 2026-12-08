"""
Filename: charts.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17

Diagrams generated from MEASURED runs (matplotlib, so they are rebuilt inside Docker):
    task_graph.png        the job's task/dependency graph (levels, resources, critical path)
    gantt_<name>.png      which worker ran which task when (think / wait / hold phases)
    strong_scaling.png    speedup vs workers, with the ideal and work/span bounds
    weak_scaling.png      efficiency when the job grows with the worker count
"""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, Patch  # noqa: E402

COLORS = {"database": "#3f73d8", "code": "#2e7d52", "wait": "#f2a93b", "late": "#c62828",
          "join": "#6a1b9a"}


def task_graph_png(graph, path: Path) -> None:
    cols: dict[int, list[str]] = {}
    for t in graph.order:
        cols.setdefault(graph.tasks[t].level, []).append(t)
    for v in cols.values():
        v.sort()
    rows = max(len(v) for v in cols.values()) if cols else 1
    fig, ax = plt.subplots(figsize=(12, 0.55 * rows + 2))
    pos = {}
    for i, t in enumerate(cols.get(0, [])):
        pos[t] = (0.0, rows - i)
    for lv in sorted(cols):                       # consumers sit on the row of their producer
        if lv == 0:
            continue
        for i, t in enumerate(cols[lv]):
            d = graph.tasks[t].depends_on[0]
            pos[t] = (lv * 4.2, pos[d][1])
    jx = (max(cols) + 1) * 4.2
    pos["join"] = (jx, rows / 2)
    cp = set(graph.critical_path())
    for t, (x, y) in pos.items():
        if t == "join":
            ax.text(x, y, "join\n(deterministic\naggregate)", ha="center", va="center", fontsize=9,
                    color="white", bbox=dict(boxstyle="round,pad=0.5", fc=COLORS["join"]))
            continue
        s = graph.tasks[t]
        label = f"{t}  {s.agent}.{s.operation}\n[{', '.join(s.resources) or 'no resource'}]"
        ax.text(x, y, label, ha="center", va="center", fontsize=7.5, color="white",
                bbox=dict(boxstyle="round,pad=0.4", fc=COLORS[s.agent],
                          ec="#c62828" if t in cp else "white", lw=2.5 if t in cp else 1))
    for t, s in graph.tasks.items():
        for d in s.depends_on:
            ax.add_patch(FancyArrowPatch((pos[d][0] + 1.15, pos[d][1]), (pos[t][0] - 1.15, pos[t][1]),
                                         arrowstyle="-|>", mutation_scale=14, lw=2, color="#c62828"))
            ax.text((pos[d][0] + pos[t][0]) / 2, (pos[d][1] + pos[t][1]) / 2 + 0.2,
                    "RAW: forward\ncourse_codes, emails", fontsize=6.5, ha="center", color="#c62828")
        if not graph.consumers[t]:
            ax.add_patch(FancyArrowPatch((pos[t][0] + 1.15, pos[t][1]), (jx - 0.75, pos["join"][1]),
                                         arrowstyle="-|>", mutation_scale=8, lw=0.6,
                                         color="#999999", linestyle=":"))
    ax.set_xlim(-2, jx + 1.5)
    ax.set_ylim(0, rows + 1)
    ax.axis("off")
    for lv in cols:
        ax.text(lv * 4.2, rows + 0.7, f"level {lv}", ha="center", fontsize=9, weight="bold")
    s = graph.summary()
    ax.set_title(f"{graph.job_id}: {s['tasks']} agent tasks from {s['questions']} questions, "
                 f"{s['edges']} data edge(s), critical path {' -> '.join(s['critical_path'])} "
                 f"(red border)", fontsize=10)
    ax.legend(handles=[Patch(color=COLORS["database"], label="database agent"),
                       Patch(color=COLORS["code"], label="code agent"),
                       Patch(color="#c62828", label="data dependency (RAW)")],
              loc="upper right", fontsize=8)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)


def _lanes(intervals) -> list[tuple]:
    """LangGraph does not name its worker threads: place each node in the first free lane."""
    ends, out = [], []
    for s, e, t, _ in sorted(intervals):
        for i, end in enumerate(ends):
            if end <= s:
                ends[i] = e
                break
        else:
            ends.append(e)
            i = len(ends) - 1
        out.append((s, e, t, f"slot {i}"))
    return out


def gantt_png(run, path: Path, title: str) -> None:
    rows = {}
    ints = run.intervals()
    if run.cfg.backend == "langgraph":
        ints = _lanes(ints)
    for s, e, t, w in sorted(ints):
        rows.setdefault(w, []).append((s, e, t))
    workers = sorted(rows)
    fig, ax = plt.subplots(figsize=(12, 0.6 * len(workers) + 2.2))
    for i, w in enumerate(workers):
        for s, e, t in rows[w]:
            rec = run.table[t]
            agent = run.graph.tasks[t].agent
            late = rec.state in ("timed_out", "cancelled")
            ax.barh(i, e - s, left=s, color=COLORS["late"] if late else COLORS[agent],
                    edgecolor="white", height=0.7)
            if rec.claimed_ms and rec.waited_ms > 0.5:        # resource wait inside the bar
                ax.barh(i, rec.waited_ms, left=rec.claimed_ms - rec.waited_ms,
                        color=COLORS["wait"], height=0.35)
            ax.text(s + 1, i - 0.22, t, ha="left", va="center", fontsize=6.5, color="white")
    join = next((ev.t_ms for ev in run.events if ev.kind == "join"), None)
    if join:
        ax.axvline(join, color=COLORS["join"], ls="--", lw=1)
        ax.text(join, -0.45, " join", color=COLORS["join"], fontsize=8)
    ax.set_yticks(range(len(workers)), workers)
    ax.set_xlabel("time since job start (ms)")
    m = run.metrics()
    ax.set_title(f"{title}: makespan {m['makespan_ms']:.0f} ms, utilization "
                 f"{m['utilization'] * 100:.0f} %, resource wait {m['resource_wait_ms']:.0f} ms",
                 fontsize=10)
    ax.legend(handles=[Patch(color=COLORS["database"], label="database task"),
                       Patch(color=COLORS["code"], label="code task"),
                       Patch(color=COLORS["wait"], label="waiting for a shared resource"),
                       Patch(color=COLORS["late"], label="revoked (timeout/cancel)")],
              loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=4, fontsize=7, frameon=False)
    ax.invert_yaxis()
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)


def scaling_png(series: dict, bounds: dict, path: Path, title: str, ylabel: str,
                ideal: str = "linear") -> None:
    fig, ax = plt.subplots(figsize=(8, 5))
    ns = sorted({n for pts in series.values() for n, _ in pts})
    if ideal == "linear":
        ax.plot(ns, ns, "k:", label="ideal (linear)")
    else:
        ax.plot(ns, [1.0] * len(ns), "k:", label="ideal")
    for name, val in bounds.items():
        ax.axhline(val, ls="--", lw=1, color="#888888")
        ax.text(ns[0], val, f" {name} = {val:.2f}", fontsize=8, va="bottom", color="#555555")
    for name, pts in series.items():
        pts = sorted(pts)
        ax.plot([p[0] for p in pts], [p[1] for p in pts], "o-", label=name)
        for n, v in pts:
            ax.annotate(f"{v:.2f}", (n, v), textcoords="offset points", xytext=(4, 4), fontsize=7)
    ax.set_xscale("log", base=2)
    ax.set_xticks(ns, [str(n) for n in ns])
    ax.set_xlabel("agent workers N")
    ax.set_ylabel(ylabel)
    ax.set_title(title, fontsize=10)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
