"""
Filename: pipeline.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15

Runs a batch of requests through the five stages in one of two modes.

SEQUENTIAL  one request goes through S1..S5 before the next one is admitted
            (like a single-cycle / unpipelined processor: one "instruction" at a time)

OVERLAPPED  every stage has its own worker thread, connected by BOUNDED queues
            (the pipeline registers). While request 2 is classified, request 1 can
            already be dispatched, and so on, so up to 5+ requests are in flight.

                      q_in(4)      q12(2)       q23(2)       q34(2)       q45(2)
    feeder --admit--> [S1 intake] --> [S2 classify] --> [S3 dispatch] --> [S4 process x2] --> [S5 synthesize]
                                                                          (2 workers share
                                                                           student_db etc.)

QUEUE / WAIT / BACKPRESSURE rules
  * every queue has a fixed capacity; a stage that finishes while the next queue
    is full WAITS (stalls) until there is room. The stall is recorded on that
    stage's trace row ("stalled N ms: next queue full").
  * admission policy "block": the feeder waits for room in q_in (no request lost).
    admission policy "reject": if q_in is full the request is completed at once
    with status error / pipeline_busy (it never enters S1).
  * S4 has two workers, so two requests can need the same shared resource at
    the same time; the ResourceManager makes one of them wait (structural conflict).
  * S5 is a single worker and the supervisor releases responses in admission
    order, so the output order is deterministic even if S4 finishes out of order.

Project 16 adds, for every batch:
  * one HazardUnit shared by the stages and the ResourceManager (all hazard events)
  * a DIRECTOR thread per request that has scripted "actions": it waits for a named
    hazard-unit signal and then amends or cancels the request (deterministic control
    hazards: the same event happens at the same point on every run)
  * a RECOVERY CHECK after the batch (hazards.check_invariants): resources released,
    capacity never exceeded, scoreboard empty, every work item ended exactly once,
    one response per request, no stale result in any answer, every hazard resolved
"""

from __future__ import annotations

import queue
import statistics
import threading
import time

from korra_pipeline.contracts import STAGES, PipelineResponse, PipelineTrace
from korra_pipeline.hazards import HazardUnit, check_invariants
from korra_pipeline.resources import ResourceManager
from korra_pipeline.stages import StageConfig, Stages
from korra_pipeline.supervisor import PipelineViolation, Supervisor

_STOP = object()


class PipelineConfig:
    def __init__(self, stage_ms: dict | None = None, queue_capacity: int = 2,
                 admission_capacity: int = 4, admission_policy: str = "block",
                 process_workers: int = 2, item_timeout_s: float = 10.0,
                 resource_timeout_s: float = 10.0, capacity: dict | None = None,
                 arrival_gap_ms: float = 0.0, log_routes: bool = True,
                 forwarding: bool = True, writeback_ms: float = 0.0, multi_issue: bool = True,
                 decision_retries: int = 1):
        self.stage_ms = stage_ms or {}
        self.queue_capacity, self.admission_capacity = queue_capacity, admission_capacity
        self.admission_policy = admission_policy
        self.process_workers = process_workers
        self.item_timeout_s, self.resource_timeout_s = item_timeout_s, resource_timeout_s
        self.capacity = capacity
        self.arrival_gap_ms = arrival_gap_ms
        self.log_routes = log_routes
        self.forwarding, self.writeback_ms = forwarding, writeback_ms        # P16
        self.multi_issue, self.decision_retries = multi_issue, decision_retries


class BatchResult:
    def __init__(self, mode, responses, sup: Supervisor, res: ResourceManager, stalls,
                 makespan_ms, cfg: PipelineConfig, hu: HazardUnit | None = None,
                 actions: list | None = None):
        self.mode, self.responses, self.sup, self.res = mode, responses, sup, res
        self.stalls, self.makespan_ms, self.cfg = stalls, makespan_ms, cfg
        self.hu, self.actions = hu, actions or []
        res.wait_idle(5.0)                      # late workers of timed-out items let go first
        self.invariants = check_invariants(sup, res, hu, responses) if hu else {}

    def metrics(self) -> dict:
        lat = [r.pipeline.latency_ms for r in self.responses]
        per_stage = {s: [] for s in STAGES}
        for r in self.responses:
            for e in r.pipeline.stages:
                per_stage[e.stage].append(e.end_ms - e.start_ms)
        stage_avg = {s: round(statistics.mean(v), 1) if v else 0.0 for s, v in per_stage.items()}
        n = len(self.responses)
        return {
            "mode": self.mode, "requests": n,
            "makespan_ms": round(self.makespan_ms, 1),
            "throughput_rps": round(n / (self.makespan_ms / 1000), 2) if self.makespan_ms else 0,
            "latency_ms": {"mean": round(statistics.mean(lat), 1) if lat else 0,
                           "min": round(min(lat), 1) if lat else 0,
                           "max": round(max(lat), 1) if lat else 0},
            "stage_avg_ms": stage_avg,
            "statuses": {s: sum(r.status == s for r in self.responses)
                         for s in sorted({r.status for r in self.responses})},
            "resources": self.res.summary(),
            "stalls": len(self.stalls),
            "stall_ms": round(sum(s["ms"] for s in self.stalls), 1),
            "violations": list(self.sup.violations),
            "output_order": [r.seq for r in self.responses],
            "hazards": self.hu.summary() if self.hu else {},
            "redirects": sum(r.pipeline.path_epoch for r in self.responses),
            "invariants_ok": all(ok for ok, _ in self.invariants.values()),
        }


class Pipeline:
    def __init__(self, config: PipelineConfig | None = None):
        self.cfg = config or PipelineConfig()

    def _new(self, mode):
        sup = Supervisor()
        hu = HazardUnit(sup.now_ms)
        res = ResourceManager(self.cfg.capacity, timeout_s=self.cfg.resource_timeout_s,
                              hazards=hu)
        c = self.cfg
        st = Stages(sup, res, StageConfig(c.stage_ms, c.item_timeout_s, c.log_routes,
                                          forwarding=c.forwarding, writeback_ms=c.writeback_ms,
                                          multi_issue=c.multi_issue,
                                          decision_retries=c.decision_retries),
                    mode=mode, hazards=hu)
        self._actions, self._directors = [], []
        return sup, res, st

    @staticmethod
    def _finish(sup: Supervisor, rid: str, out: dict) -> None:
        resp = PipelineResponse(**out)
        st = sup.requests[rid]
        resp.pipeline.stages = list(st.events)
        resp.pipeline.latency_ms = round(sup.now_ms() - st.admitted_ms, 2)
        sup.complete(resp)

    def _admit(self, sup: Supervisor, st: Stages, req: dict):
        state = sup.admit(req.get("request_id"))
        if req.get("faults"):
            st.faults[state.request_id] = req["faults"]
        for act in req.get("actions") or []:
            self._direct(sup, st, state.request_id, act)
        return state, {"context": req.get("context") or {}, "text": req.get("text")}

    def _direct(self, sup: Supervisor, st: Stages, rid: str, act: dict) -> None:
        """P16 director: when signal `when` fires, amend or cancel request `rid`."""
        when = act["when"].format(rid=rid)
        log = {"request_id": rid, "when": when, "do": act["do"], "text": act.get("text")}
        self._actions.append(log)

        def go():
            log["fired"] = st.hu.wait_signal(when, act.get("timeout_s", 10.0))
            log["at_ms"] = sup.now_ms()
            if act["do"] == "amend":
                log["accepted"], log["result"] = sup.amend(rid, act["text"])
            else:
                log["accepted"], log["result"] = sup.cancel(rid)
            st.hu.signal(f"action_done:{rid}")
        th = threading.Thread(target=go, daemon=True, name=f"director-{rid}")
        self._directors.append(th)
        th.start()

    def _join_directors(self) -> None:
        for th in self._directors:          # a scripted action whose signal never came
            th.join(1.0)                    # is reported as fired=False

    # ================================================================ sequential
    def run_sequential(self, requests: list[dict]) -> BatchResult:
        sup, res, st = self._new("sequential")
        sup.reset_clock()
        t0 = time.perf_counter()
        for req in requests:
            if self.cfg.arrival_gap_ms and req is not requests[0]:
                time.sleep(self.cfg.arrival_gap_ms / 1000)
            try:
                state, rec = self._admit(sup, st, req)
            except PipelineViolation:
                continue
            for stage in STAGES:
                rec = st.run(stage, state.request_id, rec)
            self._finish(sup, state.request_id, rec)
        out = sup.wait_all(len(sup.requests), 1)
        self._join_directors()
        return BatchResult("sequential", out, sup, res, [],
                           (time.perf_counter() - t0) * 1000, self.cfg, st.hu, self._actions)

    # ================================================================ overlapped
    def run_overlapped(self, requests: list[dict]) -> BatchResult:
        sup, res, st = self._new("overlapped")
        cap = self.cfg.queue_capacity
        q_in = queue.Queue(self.cfg.admission_capacity)
        qs = [queue.Queue(cap) for _ in range(4)]           # q12 q23 q34 q45
        stalls: list[dict] = []
        stall_lock = threading.Lock()
        W = self.cfg.process_workers

        def put(q, item, rid, stage):
            t = time.perf_counter()
            q.put(item)                                     # blocks while full: backpressure
            ms = (time.perf_counter() - t) * 1000
            if ms > 1.0 and rid is not None:
                with stall_lock:
                    stalls.append({"request_id": rid, "stage": stage, "ms": round(ms, 1)})
                ev = next((e for e in reversed(sup.requests[rid].events) if e.stage == stage), None)
                if ev is not None:
                    ev.note = (ev.note + f"; stalled {ms:.0f} ms: next queue full").strip("; ")

        def stage_worker(stage, q_from, q_to, n_stop_in=1, n_stop_out=1):
            stops = 0
            while True:
                item = q_from.get()
                if item is _STOP:
                    stops += 1
                    if stops >= n_stop_in:
                        for _ in range(n_stop_out):
                            q_to.put(_STOP)
                        return
                    continue
                rid, rec = item
                out = st.run(stage, rid, rec)
                put(q_to, (rid, out), rid, stage)

        def process_worker():
            while True:
                item = qs[2].get()
                if item is _STOP:
                    qs[3].put(_STOP)
                    return
                rid, rec = item
                out = st.run("process", rid, rec)
                put(qs[3], (rid, out), rid, "process")

        def synth_worker():
            stops = 0
            while True:
                item = qs[3].get()
                if item is _STOP:
                    stops += 1
                    if stops >= W:
                        return
                    continue
                rid, rec = item
                self._finish(sup, rid, st.run("synthesize", rid, rec))

        threads = [threading.Thread(target=stage_worker, args=("intake", q_in, qs[0]), daemon=True),
                   threading.Thread(target=stage_worker, args=("classify", qs[0], qs[1]), daemon=True),
                   threading.Thread(target=stage_worker, args=("dispatch", qs[1], qs[2], 1, W),
                                    daemon=True)]
        threads += [threading.Thread(target=process_worker, daemon=True) for _ in range(W)]
        threads.append(threading.Thread(target=synth_worker, daemon=True))
        sup.reset_clock()
        t0 = time.perf_counter()
        for th in threads:
            th.start()
        admitted = 0
        for i, req in enumerate(requests):
            if self.cfg.arrival_gap_ms and i:
                time.sleep(self.cfg.arrival_gap_ms / 1000)
            try:
                state, rec = self._admit(sup, st, req)
            except PipelineViolation:
                continue
            admitted += 1
            if self.cfg.admission_policy == "reject":
                try:
                    q_in.put_nowait((state.request_id, rec))
                except queue.Full:
                    self._busy(sup, state)
            else:
                put(q_in, (state.request_id, rec), None, "admission")
        q_in.put(_STOP)
        timeout = 30 + admitted * (self.cfg.item_timeout_s + 1)
        out = sup.wait_all(admitted, timeout)
        makespan = (time.perf_counter() - t0) * 1000
        for th in threads:
            th.join(2)
        self._join_directors()
        return BatchResult("overlapped", out, sup, res, stalls, makespan, self.cfg, st.hu,
                           self._actions)

    def _busy(self, sup: Supervisor, state) -> None:
        """Admission queue full under policy 'reject': complete at once with pipeline_busy."""
        sup.transition(state.request_id, "failed")
        trace = PipelineTrace(request_status="completed",
                              status_history=state.history + ["completed"], stages=[],
                              mode="overlapped")
        resp = PipelineResponse(request_id=state.request_id, seq=state.seq, route="unsupported",
                                status="error", reason_code="pipeline_busy",
                                answer="Korra is busy (admission queue full). "
                                       "Please send the request again.", pipeline=trace)
        resp.pipeline.latency_ms = round(sup.now_ms() - state.admitted_ms, 2)
        sup.complete(resp)

    def run(self, requests: list[dict], mode: str) -> BatchResult:
        return self.run_overlapped(requests) if mode == "overlapped" else \
            self.run_sequential(requests)
