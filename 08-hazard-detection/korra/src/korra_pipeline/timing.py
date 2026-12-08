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


# ================================================================ Project 16: hazard timing
HAZ_COLOR = {"structural": "#d62728", "data": "#1f77b4", "control": "#2ca02c"}


def hazard_text(responses) -> str:
    """One line per hazard: when it was detected, how and when it was resolved."""
    out = [f"{'hazard':<6} {'class':<10} {'kind':<20} {'request/work item':<26} "
           f"{'detected':>9} {'resolved':>9} {'cost ms':>8}  resolution / note"]
    for r in responses:
        for h in r.pipeline.hazards:
            who = (h.work_item or h.request_id).replace(h.request_id, h.request_id[:10])
            out.append(f"{h.hazard_id:<6} {h.hazard_class:<10} {h.kind:<20} {who[:26]:<26} "
                       f"{h.detected_ms:>9.1f} {h.resolved_ms or 0:>9.1f} {h.cost_ms:>8.1f}  "
                       f"{h.resolution}: {h.note[:90]}")
    return "\n".join(out)


def hazard_png(responses, path: Path, title: str, subtitle: str = "") -> Path:
    """Stage bars per request (as in Project 15) plus a thin bar under each request for
    every hazard: from detection to resolution, coloured by hazard class."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    end = max([e.end_ms for r in responses for e in r.pipeline.stages] + [1])
    fig, ax = plt.subplots(figsize=(12, 2.2 + 0.75 * len(responses)))
    for y, r in enumerate(responses):
        # long bars first, so a stage REPLAYED inside another stage's slot stays visible
        k = 0
        for e in sorted(r.pipeline.stages, key=lambda e: -(e.end_ms - e.start_ms)):
            w = max(e.end_ms - e.start_ms, end / 400)
            hatch = "//" if e.status == "skipped" else ("xx" if e.status == "failed" else None)
            tag = e.stage_instance.rsplit("/", 1)[-1]
            replay = tag.startswith("e")
            ax.barh(y - 0.12, w, left=e.start_ms, height=0.3 if replay and w < end / 20 else 0.45,
                    color=COLOR[e.stage], edgecolor="black", linewidth=0.4, hatch=hatch,
                    alpha=0.5 if e.status == "skipped" else 1)
            if replay:                                    # stage of a new path epoch
                ax.text(e.start_ms, y - 0.40 - 0.09 * (k % 2), tag, fontsize=6)
                k += 1
        hs = r.pipeline.hazards
        for k, h in enumerate(hs):
            yy = y + 0.2 + 0.12 * (k % 3)
            a, b = h.detected_ms, (h.resolved_ms or h.detected_ms)
            ax.plot([a, max(b, a + end / 300)], [yy, yy], color=HAZ_COLOR[h.hazard_class], lw=3,
                    solid_capstyle="butt")
            ax.plot([a], [yy], marker="|", color="black", ms=7)
            ax.text(max(b, a) + end * 0.004, yy, f"{h.hazard_id} {h.kind} -> {h.resolution}",
                    va="center", fontsize=6.5, color=HAZ_COLOR[h.hazard_class])
    ax.set_yticks(range(len(responses)))
    ax.set_yticklabels([f"{r.request_id}\n{r.status} (epoch {r.pipeline.path_epoch})"
                        for r in responses], fontsize=7.5)
    ax.invert_yaxis()
    ax.set_xlabel("time since the batch started (ms), measured; | = hazard detected, "
                  "line = until resolved")
    ax.grid(axis="x", alpha=0.3)
    handles = [Patch(color=COLOR[s], label=f"S{i + 1} {s}") for i, s in enumerate(STAGES)]
    handles += [Patch(color=c, label=f"{k} hazard") for k, c in HAZ_COLOR.items()]
    fig.legend(handles=handles, loc="lower center", ncol=8, fontsize=7, frameon=False)
    ax.set_title(title + (f"\n{subtitle}" if subtitle else ""), fontsize=10, loc="left")
    height = 2.2 + 0.75 * len(responses)
    fig.tight_layout(rect=(0, 0.45 / height, 1, 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
    return path
