"""
Filename: timing.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15

Pipeline timing diagrams drawn from the MEASURED stage trace (StageEvent rows),
like the classic IF/ID/EX/MEM/WB diagram: one row per request, time to the right.

    text_diagram()  ASCII version for the logs (one column = `slot_ms` milliseconds)
    png_diagram()   matplotlib chart, sequential vs overlapped stacked (same time axis)
"""

from __future__ import annotations

from pathlib import Path

from korra_pipeline.contracts import STAGES

LETTER = {"intake": "I", "classify": "C", "dispatch": "D", "process": "P", "synthesize": "S"}
COLOR = {"intake": "#4C78A8", "classify": "#F58518", "dispatch": "#54A24B",
         "process": "#B279A2", "synthesize": "#E45756"}


def text_diagram(responses, slot_ms: float = 20.0, width: int = 100) -> str:
    end = max((e.end_ms for r in responses for e in r.pipeline.stages), default=0)
    slot = max(slot_ms, end / width) if end else slot_ms
    cols = int(end / slot) + 1
    lines = [f"one column = {slot:.0f} ms   I=intake C=classify D=dispatch P=process "
             f"S=synthesize  .=waiting in a queue  lower case = skipped (bubble)",
             f"{'request':<16}|" + "".join(str((c // 5) % 10) if c % 5 == 0 else " "
                                           for c in range(cols))]
    for r in responses:
        row = [" "] * cols
        evs = r.pipeline.stages
        if evs:
            first = int(evs[0].start_ms / slot)
            last = int(evs[-1].end_ms / slot)
            for c in range(first, min(last + 1, cols)):
                row[c] = "."
        for e in evs:
            ch = LETTER[e.stage]
            if e.status == "skipped":
                ch = ch.lower()
            elif e.status == "failed":
                ch = "X"
            a, b = int(e.start_ms / slot), max(int(e.start_ms / slot), int(e.end_ms / slot) - 1)
            for c in range(a, min(b + 1, cols)):
                row[c] = ch
        lines.append(f"{r.request_id[:15]:<16}|" + "".join(row) + f"| {r.status}")
    return "\n".join(lines)


def png_diagram(batches, path: Path, title: str) -> Path:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    end = max(e.end_ms for b in batches for r in b.responses for e in r.pipeline.stages)
    n = max(len(b.responses) for b in batches)
    fig, axes = plt.subplots(len(batches), 1, figsize=(12, 1.2 + 0.42 * n * len(batches)),
                             sharex=True, squeeze=False)
    for ax, b in zip(axes[:, 0], batches):
        m = b.metrics()
        for y, r in enumerate(b.responses):
            for e in r.pipeline.stages:
                w = max(e.end_ms - e.start_ms, end / 400)
                hatch = "//" if e.status == "skipped" else ("xx" if e.status == "failed" else None)
                ax.barh(y, w, left=e.start_ms, color=COLOR[e.stage], edgecolor="black",
                        linewidth=0.4, hatch=hatch, alpha=0.5 if e.status == "skipped" else 1)
            for w in r.pipeline.resource_waits:
                ax.text(r.pipeline.stages[-1].end_ms + end * 0.005, y,
                        f"waited {w.waited_ms:.0f} ms for {w.resource}", va="center", fontsize=7)
        ax.set_yticks(range(len(b.responses)))
        ax.set_yticklabels([f"{r.seq}: {r.route}" for r in b.responses], fontsize=8)
        ax.invert_yaxis()
        ax.set_title(f"{b.mode}: makespan {m['makespan_ms']:.0f} ms, throughput "
                     f"{m['throughput_rps']} req/s, mean latency {m['latency_ms']['mean']:.0f} ms",
                     fontsize=10, loc="left")
        ax.grid(axis="x", alpha=0.3)
    axes[-1, 0].set_xlabel("time since the batch started (ms), measured")
    fig.legend(handles=[Patch(color=COLOR[s], label=f"S{i + 1} {s}") for i, s in enumerate(STAGES)],
               loc="upper right", ncol=5, fontsize=8)
    fig.suptitle(title, x=0.01, ha="left", fontsize=11)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path
