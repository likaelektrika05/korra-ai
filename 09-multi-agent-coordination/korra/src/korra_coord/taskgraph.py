"""
Filename: taskgraph.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17, Section 1 (task graph and concurrency design)

DECOMPOSE a multi-part request into agent tasks and their dependencies.

A job is a list of questions sent together (for example an instructor's
"course audit": six questions in one message). Each question is decoded by the
Project 14 Decision/Routing agent (reused through the Project 15 classify contract)
into a plan of agent steps. Every plan step becomes ONE task:

    question q, plan step s   ->   task  q<q>.s<s>   on the database or code agent

Dependencies (edges of the graph):
  * DATA (true / RAW) dependency: a plan step with depends_on = k reads the result of
    step k of the same question (rule C1: code.extract_references -> database.verify_references).
    Edge q.k -> q.s, and q.k is the consumer's `input_from` (operand forwarding).
  * Everything else is INDEPENDENT: different questions never read each other's results,
    and the two steps of a C2 question do not pass data. Those tasks may run in parallel.
  * The JOIN node (aggregation) depends on every task: it runs once, after all tasks
    reached a terminal state (a barrier), and is the only owner of the final result.

Shared resources do NOT create edges: two independent tasks that both need student_db
may run in either order; the Project 16 arbiter serializes them at run time
(a structural conflict, not a dependency).

The module also computes, for the scheduler and for Section 4:
  level      longest chain of producers above a task (0 = ready at once)
  rank_ms    bottom level = est_ms + max(rank of its consumers): the length of the
             longest path from the task to the join. Tasks with the larger rank are
             scheduled first (critical-path-first list scheduling, HLFET).
  critical path, total work, and the work/span bound on speedup.
"""

from __future__ import annotations

from collections import deque

from korra_coord.contracts import QuestionPlan, TaskSpec
from korra_multipath.contracts import AgentRequest, RouteDecision
from korra_multipath.router import DecisionRoutingAgent
from korra_pipeline.stages import resources_for


class GraphError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


# Estimated service time per agent call, used only for the scheduling priority
# (rank_ms) and the work/span bound. Real times are measured in Section 4.
EST_MS = {"database": 6.0, "code": 8.0}


class TaskGraph:
    def __init__(self, job_id: str, caller: dict, questions: list[QuestionPlan],
                 tasks: dict[str, TaskSpec], sim_ms: dict[str, float] | None = None):
        self.job_id, self.caller = job_id, caller
        self.questions, self.tasks = questions, tasks
        self.sim_ms = sim_ms or {}
        self.consumers: dict[str, list[str]] = {t: [] for t in tasks}
        for t in tasks.values():
            for d in t.depends_on:
                if d not in tasks:
                    raise GraphError("missing_dependency", f"{t.task_id} depends on unknown {d}")
                self.consumers[d].append(t.task_id)
        for v in self.consumers.values():
            v.sort()
        self.order = self.topological_order()          # raises cycle_detected
        self._annotate()

    # ---------------------------------------------------------------- structure
    def topological_order(self) -> list[str]:
        """Kahn's algorithm. A cycle would make some task wait for itself forever
        (a deadlock built into the plan), so the graph is refused before anything runs."""
        indeg = {t: len(s.depends_on) for t, s in self.tasks.items()}
        q = deque(sorted(t for t, d in indeg.items() if d == 0))
        out = []
        while q:
            t = q.popleft()
            out.append(t)
            for c in self.consumers[t]:
                indeg[c] -= 1
                if indeg[c] == 0:
                    q.append(c)
        if len(out) != len(self.tasks):
            stuck = sorted(t for t, d in indeg.items() if d > 0)
            raise GraphError("cycle_detected", f"dependency cycle among {stuck}")
        return out

    def _annotate(self) -> None:
        for t in self.order:                               # level: top-down
            s = self.tasks[t]
            s.level = max((self.tasks[d].level + 1 for d in s.depends_on), default=0)
            s.est_ms = EST_MS[s.agent] + self.sim_ms.get(s.agent, 0.0)
        for t in reversed(self.order):                     # rank: bottom-up
            s = self.tasks[t]
            s.rank_ms = round(s.est_ms + max((self.tasks[c].rank_ms for c in self.consumers[t]),
                                             default=0.0), 2)

    def roots(self) -> list[str]:
        return [t for t in self.order if not self.tasks[t].depends_on]

    def independent_pairs(self) -> int:
        """Number of task pairs with no path between them (could overlap)."""
        reach = {t: set() for t in self.tasks}
        for t in reversed(self.order):
            for c in self.consumers[t]:
                reach[t] |= {c} | reach[c]
        ids = sorted(self.tasks)
        return sum(1 for i, a in enumerate(ids) for b in ids[i + 1:]
                   if b not in reach[a] and a not in reach[b])

    def critical_path(self) -> list[str]:
        if not self.tasks:
            return []
        cur = max(self.roots(), key=lambda t: (self.tasks[t].rank_ms, -self.order.index(t)))
        path = [cur]
        while self.consumers[cur]:
            cur = max(self.consumers[cur], key=lambda t: self.tasks[t].rank_ms)
            path.append(cur)
        return path

    def summary(self) -> dict:
        work = sum(s.est_ms for s in self.tasks.values())
        span = max((s.rank_ms for s in self.tasks.values()), default=0.0)
        levels = {}
        for s in self.tasks.values():
            levels.setdefault(s.level, []).append(s.task_id)
        return {"job_id": self.job_id, "questions": len(self.questions),
                "tasks": len(self.tasks),
                "edges": sum(len(s.depends_on) for s in self.tasks.values()),
                "roots": len(self.roots()), "levels": {k: sorted(v) for k, v in sorted(levels.items())},
                "independent_pairs": self.independent_pairs(),
                "critical_path": self.critical_path(),
                "est_work_ms": round(work, 1), "est_span_ms": round(span, 1),
                "max_speedup_work_over_span": round(work / span, 2) if span else 0.0}

    def resources_used(self) -> dict[str, list[str]]:
        use: dict[str, list[str]] = {}
        for s in self.tasks.values():
            for r in s.resources:
                use.setdefault(r, []).append(s.task_id)
        return {k: sorted(v) for k, v in sorted(use.items())}

    # ---------------------------------------------------------------- diagram
    def mermaid(self) -> str:
        lines = ["flowchart LR"]
        cp = set(self.critical_path())
        for qp in self.questions:
            lines.append(f'  subgraph Q{qp.index}["q{qp.index:02d} {qp.decision.route} '
                         f'({qp.decision.rule})"]')
            for tid in qp.task_ids:
                s = self.tasks[tid]
                res = ",".join(s.resources) or "no resource"
                lines.append(f'    {_mid(tid)}["{tid}<br/>{s.agent}.{s.operation}<br/>'
                             f'[{res}]"]')
            if not qp.task_ids:
                lines.append(f'    {_mid(f"q{qp.index:02d}.none")}(["no task: '
                             f'{qp.decision.route}"])')
            lines.append("  end")
        lines.append('  JOIN{{"join<br/>deterministic aggregate"}}')
        for s in self.tasks.values():
            for d in s.depends_on:
                lines.append(f"  {_mid(d)} ==>|data: {s.task_id} reads {d}| {_mid(s.task_id)}")
            if not self.consumers[s.task_id]:
                lines.append(f"  {_mid(s.task_id)} -.-> JOIN")
        for t in cp:
            lines.append(f"  style {_mid(t)} stroke:#c62828,stroke-width:3px")
        return "\n".join(lines) + "\n"


def _mid(tid: str) -> str:
    return tid.replace(".", "_")


# ==================================================================== planning
def plan_job(job_id: str, questions: list[str], caller: dict,
             sim_ms: dict[str, float] | None = None,
             extra_edges: list[tuple[str, str]] | None = None) -> TaskGraph:
    """Decode every question with the Project 14 router and build the task graph.
    extra_edges (tests only) adds producer->consumer edges, e.g. to inject a cycle."""
    router = DecisionRoutingAgent()
    plans, tasks = [], {}
    for qi, text in enumerate(questions):
        req = AgentRequest(request_id=f"{job_id}/q{qi:02d}", step=0, path="decision",
                           operation="route", params={"text": text}, caller=caller)
        res = router.handle(req)
        if res.status != "success":
            raise GraphError("router_error", f"q{qi:02d}: {res.error.message if res.error else ''}")
        decision = RouteDecision.model_validate(res.data["decision"])
        qp = QuestionPlan(index=qi, text=text, decision=decision)
        for si, step in enumerate(decision.plan):
            tid = f"q{qi:02d}.s{si}"
            dep = f"q{qi:02d}.s{step.depends_on}" if step.depends_on is not None else None
            tasks[tid] = TaskSpec(task_id=tid, question=qi, step=si, agent=step.path,
                                  operation=step.operation, params=dict(step.params),
                                  depends_on=[dep] if dep else [], input_from=dep,
                                  resources=resources_for(step.path, step.operation, step.params))
            qp.task_ids.append(tid)
        plans.append(qp)
    for a, b in extra_edges or []:
        if b in tasks and a not in tasks[b].depends_on:
            tasks[b].depends_on.append(a)
    return TaskGraph(job_id, caller, plans, tasks, sim_ms)
