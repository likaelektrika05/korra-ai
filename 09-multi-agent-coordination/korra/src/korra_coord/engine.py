"""
Filename: engine.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17, Sections 2 and 3

THE COORDINATOR (scheduler + synchronization) for a job's task graph.

                         work_q (TaskMessage)              inbox (ResultMessage)
    +-------------+   ------------------------>  W0 .. W(N-1)  ------------------------>  +-------------+
    | COORDINATOR |      at most N outstanding      agent workers  "started" / "result"      | COORDINATOR |
    |  (1 thread) |  <--------------------------------------------------------------------- |             |
    +-------------+                                                                         +-------------+
        owns: the task table (states, owners, attempts), the ready queue, the deadlines
        workers own nothing; they only send messages

SCHEDULING (Section 2)
  * ONLY READY TASKS RUN. A task becomes ready when every producer has COMMITTED its
    result; its operands are then copied from the committed result (forwarding).
  * BOUNDED CONCURRENCY. The coordinator keeps N credits (N = max_workers). A task is
    dispatched only when a credit is free, so never more than N agent tasks run at once.
    A worker returns its credit only when it actually stops working, even after a
    timeout, so the bound holds for real threads, not just on paper.
  * PRIORITY. Ready tasks are taken by largest bottom level (rank_ms, longest path to
    the join) first, then by task id: critical-path-first list scheduling. Deterministic.
  * STATE + OWNERSHIP. Each task row has one state (contracts.ALLOWED machine), the
    worker that owns it, the attempt number and timestamps. Only this thread writes rows.

POLICIES (Section 1 "completion, cancellation, timeout, failure")
  completion   a task completes when its attempt COMMITS at the blackboard (atomic, once)
  failure      isolate (default): the task's dependents are SKIPPED (dependency_failed),
               every unrelated branch continues. fail_fast: the whole job is cancelled.
  retry        an error result with a transient code (tool_failure) is retried up to
               `retries` times after `retry_backoff_ms`; a new attempt gets a new token
  timeout      a running task past its deadline is REVOKED (timed_out); its dependents
               are skipped; if its worker answers later the result is refused (late)
  cancellation cancel_job(): pending/ready tasks -> cancelled; running tasks are revoked
               (cooperative: a worker waiting for "think" time or for a resource stops at
               once, ClaimAborted); nothing is committed after the cancel
  resources    claimed through the Project 16 arbiter: fixed global order (no deadlock),
               structural hazard detected before the grant, oldest dispatch first

BACKENDS
  dataflow   the coordinator above with N worker threads (default)
  inline     the same scheduling and commit rules run in ONE thread, no queues
             (sequential baseline that measures the coordination overhead itself)
  langgraph  lg_backend.py: the same tasks as nodes of a LangGraph StateGraph
             (super-step / barrier scheduling) for comparison
"""

from __future__ import annotations

import heapq
import queue
import random
import threading
import time
from collections import Counter

from korra_coord.blackboard import Blackboard, TaskToken, facts_from
from korra_coord.contracts import (ALLOWED, TERMINAL, CoordEvent, ResultMessage, TaskMessage,
                                   TaskRecord)
from korra_coord.taskgraph import TaskGraph
from korra_multipath.code_agent import CodeAnalysisAgent
from korra_multipath.contracts import AgentError, AgentRequest, AgentResult
from korra_multipath.db_agent import DatabaseSearchAgent
from korra_pipeline.hazards import HazardUnit
from korra_pipeline.resources import ClaimAborted, ResourceManager, ResourceTimeout

TRANSIENT = ("tool_failure",)
OK_STATUSES = ("success", "not_found", "refused")     # a valid answer from the agent


class CoordError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class CoordConfig:
    def __init__(self, max_workers: int = 4, backend: str = "dataflow",
                 failure_policy: str = "isolate", task_timeout_s: float = 10.0,
                 resource_timeout_s: float = 10.0, retries: int = 1,
                 retry_backoff_ms: float = 10.0, sim_ms: dict | None = None,
                 service_ms: dict | None = None, faults: dict | None = None,
                 cancel_at: str | None = None, safe_state: bool = True,
                 jitter_ms: float = 0.0, seed: int | None = None,
                 capacity: dict | None = None):
        self.max_workers = max(1, int(max_workers))
        self.backend = backend
        self.failure_policy = failure_policy
        self.task_timeout_s, self.resource_timeout_s = task_timeout_s, resource_timeout_s
        self.retries, self.retry_backoff_ms = retries, retry_backoff_ms
        # SIMULATED times (labelled everywhere they are used):
        #   sim_ms      agent "thinking" time (stands in for a model call), OUTSIDE resources
        #   service_ms  time the agent holds its shared resource (stands in for query / tool I/O)
        self.sim_ms = {"database": 0.0, "code": 0.0, **(sim_ms or {})}
        self.service_ms = {"database": 0.0, "code": 0.0, **(service_ms or {})}
        self.faults = faults or {}
        self.cancel_at = cancel_at
        self.safe_state = safe_state
        self.jitter_ms, self.seed = jitter_ms, seed
        self.capacity = capacity

    def describe(self) -> dict:
        return {"max_workers": self.max_workers, "backend": self.backend,
                "failure_policy": self.failure_policy, "task_timeout_s": self.task_timeout_s,
                "retries": self.retries, "sim_ms (simulated think)": self.sim_ms,
                "service_ms (simulated resource hold)": self.service_ms,
                "jitter_ms": self.jitter_ms, "safe_state": self.safe_state}


# ==================================================================== shared environment
class Env:
    """What every backend shares: clock, Project 16 hazard unit + arbiter, blackboard, agents."""

    def __init__(self, graph: TaskGraph, cfg: CoordConfig):
        self.graph, self.cfg = graph, cfg
        self._t0 = time.perf_counter()
        self.hu = HazardUnit(self.now)
        self.res = ResourceManager(cfg.capacity, timeout_s=cfg.resource_timeout_s, hazards=self.hu)
        self.bb = Blackboard(safe=cfg.safe_state)
        self.agents = {"database": DatabaseSearchAgent(), "code": CodeAnalysisAgent()}
        self.rng = random.Random(cfg.seed)
        self._jit = {}
        if cfg.jitter_ms:                        # per-task random delay: shuffles completion order
            for tid in sorted(graph.tasks):
                self._jit[tid] = self.rng.uniform(0, cfg.jitter_ms)

    def now(self) -> float:
        return round((time.perf_counter() - self._t0) * 1000, 3)

    def reset_clock(self) -> None:
        self._t0 = time.perf_counter()


def execute(env: Env, msg: TaskMessage, token: TaskToken, worker: str) -> ResultMessage:
    """Run ONE attempt of one task on its agent. Used by every backend."""
    spec = env.graph.tasks[msg.task_id]
    fault = env.cfg.faults.get(msg.task_id, {})
    started = env.now()

    def out(outcome, result=None, note="", claimed=None, released=None, waited=0.0):
        return ResultMessage(task_id=msg.task_id, attempt=msg.attempt, worker=worker,
                             outcome=outcome, result=result, started_ms=started,
                             claimed_ms=claimed, released_ms=released, finished_ms=env.now(),
                             waited_ms=round(waited, 2), note=note, dispatch_seq=msg.dispatch_seq)

    # 1. THINK (simulated agent reasoning, no shared resource held; cancellable)
    think = env.cfg.sim_ms.get(spec.agent, 0.0) + env._jit.get(msg.task_id, 0.0) + \
        fault.get("think_ms", 0.0)
    if think > 0 and token.event.wait(think / 1000):
        return out("cancelled", note=f"stopped while thinking: {token.why}")
    if token.revoked():
        return out("cancelled", note=f"revoked before claiming: {token.why}")
    # 2. ACT: claim the declared shared resources (Project 16 arbiter), call the agent
    claimed = released = None
    waited = 0.0
    try:
        with env.res.claim(spec.resources, request_id=env.graph.job_id,
                           owner=f"{msg.task_id}@{msg.attempt}", prio=(msg.dispatch_seq, 0),
                           abort=token.revoked, stage="coordinate") as waits:
            claimed = env.now()
            waited = sum(w.waited_ms for w in waits)
            svc = env.cfg.service_ms.get(spec.agent, 0.0) if spec.resources else 0.0
            if svc:
                time.sleep(svc / 1000)            # SIMULATED I/O while holding the resource
            if fault.get("hold_ms"):
                time.sleep(fault["hold_ms"] / 1000)   # fault: a hung tool (not cooperative)
            if fault.get("error") and msg.attempt <= fault.get("times", 1):
                result = AgentResult(request_id=env.graph.job_id, step=spec.step,
                                     path=spec.agent, operation=spec.operation, status="error",
                                     error=AgentError(code=fault["error"],
                                                      message=f"injected {fault['error']} "
                                                              f"(attempt {msg.attempt})"))
            else:
                req = AgentRequest(request_id=env.graph.job_id, step=spec.step,
                                   path=spec.agent, operation=spec.operation,
                                   params=msg.params, caller=env.graph.caller)
                result = env.agents[spec.agent].handle(req)
        released = env.now()
    except ClaimAborted as exc:
        return out("cancelled", note=str(exc), waited=exc.waited_ms)
    except ResourceTimeout as exc:
        return out("resource_timeout", note=str(exc), waited=exc.waited_ms)
    # 3. COMMIT POINT (atomic against timeout / cancel; see blackboard.py rule 2)
    publish = result.status in OK_STATUSES
    facts, counters = facts_from(spec, result) if result.status == "success" else \
        ([], {"tasks_committed": 1} if publish else {})
    ok, version, why = env.bb.try_commit(token, facts, counters, publish=publish)
    if not ok:
        return out("rejected_late", result, note=why, claimed=claimed, released=released,
                   waited=waited)
    r = out("result", result, claimed=claimed, released=released, waited=waited,
            note=f"committed v{version}" if publish else "closed (error result, not published)")
    r.commit_version = version
    return r


# ==================================================================== coordinator
class Coordinator:
    def __init__(self, graph: TaskGraph, cfg: CoordConfig | None = None):
        self.graph = graph
        self.cfg = cfg or CoordConfig()
        self.env = Env(graph, self.cfg)
        self.N = 1 if self.cfg.backend == "inline" else self.cfg.max_workers
        self.table = {t: TaskRecord(task_id=t) for t in graph.order}
        self.events: list[CoordEvent] = []
        self.tokens: dict[str, TaskToken] = {}
        self.inbox: queue.Queue = queue.Queue()
        self.work_q: queue.Queue = queue.Queue()
        self.ready: list[tuple] = []
        self.delayed: list[tuple] = []               # (ready_at_ms, task_id) for retries
        self.outstanding: dict[int, str] = {}        # dispatch_seq -> task_id (credit in use)
        self.free = self.N
        self.seq = 0
        self.job_cancelled, self.cancel_reason = False, ""
        self.commit_count: Counter = Counter()
        self.data_hazards: dict[str, object] = {}
        self.violations: list[str] = []
        self.transitions: list[tuple[str, str, str]] = []
        self.makespan_ms = 0.0
        self.attempts: list[tuple[float, float, str, str, int]] = []   # worker busy intervals

    # ---------------------------------------------------------------- bookkeeping
    def ev(self, kind: str, tid: str | None = None, worker: str | None = None,
           attempt: int | None = None, detail: str = "") -> None:
        self.events.append(CoordEvent(n=len(self.events) + 1, t_ms=self.env.now(), kind=kind,
                                      task_id=tid, worker=worker, attempt=attempt, detail=detail))

    def move(self, tid: str, new: str, detail: str = "") -> None:
        rec = self.table[tid]
        if new not in ALLOWED[rec.state]:
            self.violations.append(f"illegal {rec.state} -> {new} for {tid}")
            raise CoordError("illegal_transition", f"{tid}: {rec.state} -> {new}")
        self.transitions.append((tid, rec.state, new))
        rec.state = new
        rec.history.append(new)
        self.ev(new, tid, rec.owner, rec.attempt or None, detail)

    def terminal(self, tid: str) -> bool:
        return self.table[tid].state in TERMINAL

    # ---------------------------------------------------------------- readiness
    def _deps_ok(self, tid: str) -> tuple[bool, bool, str]:
        """(all producers terminal, all usable, reason)."""
        for d in self.graph.tasks[tid].depends_on:
            r = self.table[d]
            if r.state not in TERMINAL:
                return False, False, ""
            if r.state != "succeeded" or r.result is None or r.result.status != "success":
                why = r.state if r.state != "succeeded" else f"returned {r.result.status}"
                return True, False, f"dependency_failed: {d} {why}"
        return True, True, ""

    def _make_ready(self, tid: str) -> None:
        rec = self.table[tid]
        rec.ready_ms = self.env.now()
        hz = self.data_hazards.pop(tid, None)
        if hz is not None:
            prod = self.graph.tasks[tid].input_from
            self.env.hu.resolve(hz, "forward", cost_ms=round(rec.ready_ms, 2),
                                note=f"operands forwarded from committed {prod} "
                                     f"(v{self.table[prod].commit_version})")
        self.move(tid, "ready")
        heapq.heappush(self.ready, (-self.graph.tasks[tid].rank_ms, tid))

    def _skip(self, tid: str, reason: str) -> None:
        rec = self.table[tid]
        rec.error_code, rec.note = "dependency_failed", reason
        hz = self.data_hazards.pop(tid, None)
        if hz is not None:
            self.env.hu.resolve(hz, "squash_consumer", note=reason)
        self.move(tid, "skipped", reason)
        self._release_consumers(tid)

    def _release_consumers(self, tid: str) -> None:
        for c in self.graph.consumers[tid]:
            if self.table[c].state != "pending":
                continue
            done, usable, why = self._deps_ok(c)
            if not done:
                continue
            if usable:
                self._make_ready(c)
            else:
                self._skip(c, why)

    # ---------------------------------------------------------------- dispatch
    def _params(self, tid: str) -> dict:
        spec = self.graph.tasks[tid]
        params = dict(spec.params)
        if spec.input_from:
            prod = self.table[spec.input_from]
            params.update({k: list(prod.result.data.get(k, []))
                           for k in ("course_codes", "emails")})
            self.ev("forward", tid, detail=f"reads {spec.input_from} result committed at "
                                           f"v{prod.commit_version}")
        return params

    def _dispatch(self) -> None:
        now = self.env.now()
        while self.delayed and self.delayed[0][0] <= now:
            _, tid = heapq.heappop(self.delayed)
            if self.table[tid].state == "ready":
                heapq.heappush(self.ready, (-self.graph.tasks[tid].rank_ms, tid))
        while self.free > 0 and self.ready and not self.job_cancelled:
            _, tid = heapq.heappop(self.ready)
            rec = self.table[tid]
            if rec.state != "ready":
                continue
            rec.attempt += 1
            token = TaskToken(tid, rec.attempt)
            self.tokens[tid] = token
            msg = TaskMessage(task_id=tid, attempt=rec.attempt, params=self._params(tid),
                              dispatch_seq=self.seq)
            self.outstanding[self.seq] = tid
            self.seq += 1
            self.free -= 1
            rec.dispatched_ms = self.env.now()
            rec.deadline_ms = rec.dispatched_ms + self.cfg.task_timeout_s * 1000
            rec.owner = None
            self.move(tid, "running", f"dispatch #{msg.dispatch_seq}, "
                                      f"{self.N - self.free}/{self.N} credits in use")
            if self.cfg.backend == "inline":
                self._on_started(tid, msg.attempt, "main", self.env.now(), msg.dispatch_seq)
                self._on_result(execute(self.env, msg, token, "main"))
            else:
                self.work_q.put((msg, token))

    # ---------------------------------------------------------------- messages
    def _on_started(self, tid, attempt, worker, t_ms, dseq) -> None:
        rec = self.table[tid]
        if rec.state == "running" and rec.attempt == attempt:
            rec.owner, rec.started_ms = worker, t_ms
        self.ev("started", tid, worker, attempt, f"dispatch #{dseq}")
        if self.cfg.cancel_at == f"started:{tid}" and not self.job_cancelled:
            self.cancel_job(f"scripted cancel when {tid} started")

    def _on_result(self, m: ResultMessage) -> None:
        if m.dispatch_seq in self.outstanding:               # the worker is free again
            del self.outstanding[m.dispatch_seq]
            self.free += 1
            first = True
        else:
            first = False
        rec = self.table[m.task_id]
        if first:
            self.attempts.append((m.started_ms, m.finished_ms, m.task_id, m.worker, m.attempt))
        if not first:
            self.ev("duplicate_rejected", m.task_id, m.worker, m.attempt,
                    "second result message for the same dispatch: ignored")
            return
        if rec.state != "running" or rec.attempt != m.attempt or m.outcome == "rejected_late":
            self.ev("late_discarded", m.task_id, m.worker, m.attempt,
                    f"task is {rec.state} (attempt {rec.attempt}); "
                    f"{m.outcome}: {m.note or 'result dropped'}")
            hz = self.env.hu.detect("control", "stale_result", self.graph.job_id, "coordinate",
                                    work_item=f"{m.task_id}@{m.attempt}",
                                    note=f"result arrived after the task was {rec.state}")
            self.env.hu.resolve(hz, "discard", cost_ms=round(m.finished_ms - m.started_ms, 2),
                                note="never committed")
            return
        rec.started_ms = rec.started_ms or m.started_ms
        rec.claimed_ms, rec.released_ms, rec.finished_ms = m.claimed_ms, m.released_ms, m.finished_ms
        rec.waited_ms = m.waited_ms
        rec.owner = m.worker
        if m.outcome == "cancelled":
            rec.note = m.note
            self.move(m.task_id, "cancelled", m.note)
            return
        if m.outcome == "resource_timeout":
            self._fail(m.task_id, "resource_timeout", m.note)
            return
        res = m.result
        if res.status in OK_STATUSES:
            rec.result, rec.committed_ms = res, self.env.now()
            rec.commit_version = getattr(m, "commit_version", None)
            self.commit_count[m.task_id] += 1
            self.move(m.task_id, "succeeded",
                      f"{res.status}; committed v{rec.commit_version}"
                      + (f", waited {m.waited_ms:.0f} ms for resources" if m.waited_ms else ""))
            self._release_consumers(m.task_id)
            return
        code = res.error.code if res.error else "tool_failure"
        if code in TRANSIENT and rec.attempt <= self.cfg.retries:
            rec.note = f"attempt {rec.attempt} failed ({code}); retry"
            self.move(m.task_id, "ready", rec.note)
            heapq.heappush(self.delayed, (self.env.now() + self.cfg.retry_backoff_ms, m.task_id))
            self.ev("retry", m.task_id, m.worker, rec.attempt + 1,
                    f"after {self.cfg.retry_backoff_ms:.0f} ms backoff")
            return
        rec.result = res
        self._fail(m.task_id, code, res.error.message if res.error else "")

    def _fail(self, tid: str, code: str, note: str) -> None:
        rec = self.table[tid]
        rec.error_code, rec.note = code, note[:200]
        self.move(tid, "failed", f"{code}: {note[:120]}")
        if self.cfg.failure_policy == "fail_fast":
            self.cancel_job(f"fail_fast: {tid} failed ({code})")
        else:
            self._release_consumers(tid)          # isolate: dependents skipped, others go on

    # ---------------------------------------------------------------- timeout / cancel
    def _check_deadlines(self) -> None:
        now = self.env.now()
        for tid, rec in self.table.items():
            if rec.state == "running" and rec.deadline_ms is not None and now >= rec.deadline_ms:
                if self.env.bb.revoke(self.tokens[tid], "timeout"):
                    hz = self.env.hu.detect("control", "task_timeout", self.graph.job_id,
                                            "coordinate", work_item=f"{tid}@{rec.attempt}",
                                            note=f"no commit within {self.cfg.task_timeout_s} s")
                    self.env.hu.resolve(hz, "timeout_release", cost_ms=round(now - rec.dispatched_ms, 2),
                                        note="revoked; dependents skipped; late result refused")
                    self._fail_timeout(tid)

    def _fail_timeout(self, tid: str) -> None:
        rec = self.table[tid]
        rec.error_code = "task_timeout"
        rec.note = f"no result within {self.cfg.task_timeout_s} s"
        self.move(tid, "timed_out", rec.note)
        if self.cfg.failure_policy == "fail_fast":
            self.cancel_job(f"fail_fast: {tid} timed out")
        else:
            self._release_consumers(tid)

    def cancel_job(self, reason: str) -> None:
        if self.job_cancelled:
            return
        self.job_cancelled, self.cancel_reason = True, reason
        hz = self.env.hu.detect("control", "request_cancelled", self.graph.job_id, "coordinate",
                                note=reason)
        self.ev("job_cancel", detail=reason)
        flushed = []
        for tid in self.graph.order:
            rec = self.table[tid]
            if rec.state in ("pending", "ready"):
                rec.note = "job cancelled before start"
                self.move(tid, "cancelled", rec.note)
                flushed.append(tid)
            elif rec.state == "running":
                if self.env.bb.revoke(self.tokens[tid], "job cancelled"):
                    rec.note = "revoked while running (job cancelled)"
                    self.move(tid, "cancelled", rec.note)
                    flushed.append(tid)
        for tid, h in list(self.data_hazards.items()):
            self.env.hu.resolve(h, "squash_consumer", note="job cancelled")
            self.data_hazards.pop(tid)
        self.env.hu.resolve(hz, "flush_cancel", note=f"flushed {len(flushed)} task(s)")

    # ---------------------------------------------------------------- workers
    def _worker(self, wid: str) -> None:
        while True:
            item = self.work_q.get()
            if item is None:
                return
            msg, token = item
            self.inbox.put(("started", (msg.task_id, msg.attempt, wid, self.env.now(),
                                        msg.dispatch_seq)))
            res = execute(self.env, msg, token, wid)
            self.inbox.put(("result", res))
            if self.cfg.faults.get(msg.task_id, {}).get("duplicate"):
                self.inbox.put(("result", res.model_copy()))     # fault: duplicate message

    # ---------------------------------------------------------------- main loop
    def run(self) -> "JobRun":
        threads = []
        if self.cfg.backend != "inline":
            threads = [threading.Thread(target=self._worker, args=(f"W{i}",), daemon=True,
                                        name=f"agent-worker-{i}") for i in range(self.N)]
        self.env.reset_clock()
        t0 = time.perf_counter()
        for th in threads:
            th.start()
        self.ev("job_start", detail=f"{len(self.graph.tasks)} tasks, {self.N} worker(s), "
                                    f"backend {self.cfg.backend}")
        for tid in self.graph.order:                  # every RAW edge is a data hazard
            spec = self.graph.tasks[tid]
            if spec.input_from:
                self.data_hazards[tid] = self.env.hu.detect(
                    "data", "raw_pending_producer", self.graph.job_id, "coordinate", work_item=tid,
                    other=spec.input_from, note=f"{tid} needs {spec.input_from}'s result")
        for tid in self.graph.order:
            if not self.graph.tasks[tid].depends_on:
                self._make_ready(tid)
        self._dispatch()
        hard_stop = time.perf_counter() + 60 + len(self.table) * (self.cfg.task_timeout_s + 1)
        while not all(self.terminal(t) for t in self.table):
            if time.perf_counter() > hard_stop:
                raise CoordError("coordinator_stuck", "job did not finish")
            self._step(self._wait_budget())
        self.makespan_ms = (time.perf_counter() - t0) * 1000
        self.ev("join", detail="every task terminal; aggregating")
        # drain: workers still busy with revoked attempts finish and are refused
        drain = time.perf_counter() + 5
        while self.outstanding and time.perf_counter() < drain:
            self._step(0.05, dispatch=False)
        for _ in threads:
            self.work_q.put(None)
        for th in threads:
            th.join(2)
        while not self.inbox.empty():
            self._step(0, dispatch=False)
        self.env.res.wait_idle(2.0)
        return JobRun(self)

    def _wait_budget(self) -> float:
        now = self.env.now()
        nxt = [r.deadline_ms for r in self.table.values()
               if r.state == "running" and r.deadline_ms] + [d[0] for d in self.delayed]
        if not nxt:
            return 0.05
        return max(0.001, min(0.05, (min(nxt) - now) / 1000))

    def _step(self, wait_s: float, dispatch: bool = True) -> None:
        try:
            kind, payload = self.inbox.get(timeout=wait_s) if wait_s else self.inbox.get_nowait()
        except queue.Empty:
            kind = None
        if kind == "started":
            self._on_started(*payload)
        elif kind == "result":
            self._on_result(payload)
        self._check_deadlines()
        if dispatch:
            self._dispatch()


# ==================================================================== results
class JobRun:
    def __init__(self, c: Coordinator):
        from korra_coord.aggregate import aggregate
        self.c = c
        self.graph, self.cfg, self.env = c.graph, c.cfg, c.env
        self.table, self.events = c.table, c.events
        self.makespan_ms = c.makespan_ms
        self.aggregate = aggregate(c.graph, c.table, c.env.bb, c.job_cancelled)
        self.invariants = check_invariants(self)

    # ---------------------------------------------------------------- measurements
    def intervals(self) -> list[tuple[float, float, str, str]]:
        """(start, end, task, worker) of every attempt that really ran on a worker
        (including revoked attempts: they still occupied the worker)."""
        return [(s, e, t, w) for s, e, t, w, _ in self.c.attempts]

    def max_concurrency(self) -> int:
        pts = []
        for s, e, *_ in self.intervals():
            pts += [(s, 1), (e, -1)]
        cur = best = 0
        for _, d in sorted(pts, key=lambda p: (p[0], p[1])):
            cur += d
            best = max(best, cur)
        return best

    def metrics(self) -> dict:
        N = self.c.N
        ints = self.intervals()
        busy = {}
        for s, e, _, w in ints:
            busy[w] = busy.get(w, 0.0) + (e - s)
        span = self.makespan_ms or 1e-9
        recs = list(self.table.values())
        disp = [r.dispatched_ms - r.ready_ms for r in recs if r.dispatched_ms and r.ready_ms is not None]
        commit = [r.committed_ms - r.finished_ms for r in recs if r.committed_ms and r.finished_ms]
        states = Counter(r.state for r in recs)
        agent_ms = sum((r.result.elapsed_ms if r.result else 0.0) for r in recs)
        return {
            "backend": self.cfg.backend, "workers": N, "tasks": len(recs),
            "makespan_ms": round(self.makespan_ms, 1),
            "throughput_tps": round(len(recs) / (span / 1000), 2) if recs else 0.0,
            "busy_ms": round(sum(busy.values()), 1),
            "utilization": round(sum(busy.values()) / (N * span), 3),
            "per_worker_busy_ms": {k: round(v, 1) for k, v in sorted(busy.items())},
            "max_concurrency": self.max_concurrency(),
            "resource_wait_ms": round(sum(r.waited_ms for r in recs), 1),
            "resources": self.env.res.summary(),
            "dispatch_latency_ms_mean": round(sum(disp) / len(disp), 3) if disp else 0.0,
            "commit_latency_ms_mean": round(sum(commit) / len(commit), 3) if commit else 0.0,
            "agent_time_ms": round(agent_ms, 1),
            "bb_lock_wait_ms": round(self.env.bb.lock_wait_ms, 3),
            "states": dict(sorted(states.items())),
            "status": self.aggregate.status, "digest": self.aggregate.digest[:16],
            "invariants_ok": all(ok for ok, _ in self.invariants.values()),
        }


def check_invariants(run: JobRun) -> dict:
    """RECOVERY / CORRECTNESS CHECK after every job: {name: (ok, detail)}."""
    c, inv = run.c, {}
    states = {t: r.state for t, r in run.table.items()}
    inv["every_task_terminal_once"] = (all(s in TERMINAL for s in states.values())
                                       and all(sum(h in TERMINAL for h in r.history) == 1
                                               for r in run.table.values()),
                                       f"{Counter(states.values())}")
    dup = {t: n for t, n in c.commit_count.items() if n > 1}
    bb_commits = Counter(t for t, _, _ in run.env.bb.commits)
    inv["commit_at_most_once"] = (not dup and all(n == 1 for n in bb_commits.values()),
                                  f"duplicates: {dup or 'none'}")
    ghost = [t for t in bb_commits if states[t] != "succeeded"]
    ghost += [t for t, a in run.env.bb.closed if run.table[t].attempt == a
              and states[t] not in ("failed", "succeeded")]
    inv["no_commit_from_revoked_attempt"] = (not ghost, f"committed but not succeeded: "
                                                        f"{ghost or 'none'}")
    early = []
    for t, spec in run.graph.tasks.items():
        r = run.table[t]
        for d in spec.depends_on:
            p = run.table[d]
            if r.dispatched_ms is not None and (p.committed_ms is None or
                                                r.dispatched_ms < p.committed_ms):
                early.append(f"{t} before {d}")
    inv["only_ready_tasks_ran"] = (not early, f"started before producer commit: {early or 'none'}")
    mc = run.max_concurrency()
    inv["concurrency_bound"] = (mc <= c.N, f"max {mc} running, bound {c.N}")
    held = {r: n for r, n in run.env.res.in_use().items() if n}
    over = {r: m for r, m in run.env.res.max_in_use.items() if m > run.env.res.capacity[r]}
    inv["resources_released_capacity_kept"] = (not held and not over,
                                               f"held {held or 'none'}, over {over or 'none'}")
    inv["credits_returned"] = (c.free == c.N and not c.outstanding,
                               f"{c.free}/{c.N} free, outstanding {list(c.outstanding.values()) or 'none'}")
    lost = run.env.bb.lost_updates()
    inv["no_lost_update"] = (not lost, f"counters vs commits: lost {lost or 'none'}"
                             + ("" if run.cfg.safe_state else
                                " (UNSAFE mode: counters updated without the lock)"))
    unresolved = [e.hazard_id for e in run.env.hu.events if e.resolution == "pending"]
    inv["every_hazard_resolved"] = (not unresolved, f"unresolved {unresolved or 'none'}")
    inv["no_illegal_transition"] = (not c.violations, f"{c.violations or 'none'}")
    return inv
