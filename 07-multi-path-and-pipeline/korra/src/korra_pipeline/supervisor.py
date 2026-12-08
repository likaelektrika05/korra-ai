"""
Filename: supervisor.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15

THE SUPERVISOR (analogy: the pipeline control unit).

The supervisor does not do agent work itself. It owns the bookkeeping that
keeps overlapped requests correct:

  * admission   gives each request a request id "Q-<seq>-<hex>" and a sequence
                number (admission order); refuses a request id it has seen before
  * status      one explicit RequestStatus per request; every change goes through
                transition(), which only allows the edges in ALLOWED (an illegal
                edge is a bug and raises immediately)
  * stage trace one StageEvent per stage instance ("<request_id>/S<n>")
  * dispatch    a ledger of work-item ids. issue() succeeds ONCE per id; a second
                issue of the same id is refused with duplicate_dispatch, so no
                agent call can run twice
  * results     start_item()/finish_item() are also once-only, and complete()
                accepts exactly ONE final response per request (write-once).
                The final result therefore has one deterministic owner: S5.
  * output      completed responses are released in admission order (an
                in-order output buffer, like in-order commit), even when S4
                finishes requests out of order
"""

from __future__ import annotations

import secrets
import threading
import time

from korra_pipeline.contracts import STAGE_ID, PipelineResponse, StageEvent

ALLOWED = {
    "received": {"validated", "rejected", "failed"},
    "validated": {"classified", "rejected", "failed"},
    "classified": {"dispatched", "rejected", "failed"},
    "dispatched": {"processed", "failed"},
    "processed": {"completed"},
    "rejected": {"completed"},
    "failed": {"completed"},
    "completed": set(),
}


class PipelineViolation(Exception):
    """A coordination rule was broken (illegal transition, duplicate dispatch/completion)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class RequestState:
    def __init__(self, request_id: str, seq: int, admitted_ms: float):
        self.request_id, self.seq, self.admitted_ms = request_id, seq, admitted_ms
        self.status = "received"
        self.history = ["received"]
        self.events: list[StageEvent] = []
        self.response: PipelineResponse | None = None
        self.completed_ms: float | None = None


class Supervisor:
    def __init__(self):
        self._lock = threading.RLock()
        self._t0 = time.perf_counter()
        self._seq = 0
        self.requests: dict[str, RequestState] = {}
        self._issued: set[str] = set()
        self._started: set[str] = set()
        self._finished: set[str] = set()
        self.violations: list[dict] = []          # refused duplicates, kept as evidence
        self._next_out = 0
        self._out: list[PipelineResponse] = []
        self._out_cv = threading.Condition(self._lock)

    # ---------------------------------------------------------------- time
    def now_ms(self) -> float:
        return round((time.perf_counter() - self._t0) * 1000, 2)

    def reset_clock(self) -> None:
        self._t0 = time.perf_counter()

    # ---------------------------------------------------------------- admission
    def admit(self, request_id: str | None = None) -> RequestState:
        with self._lock:
            if request_id is not None and request_id in self.requests:
                self._violation("duplicate_request", request_id,
                                f"request id {request_id} was already admitted")
            seq = self._seq
            self._seq += 1
            rid = request_id or f"Q-{seq:03d}-{secrets.token_hex(4)}"
            st = RequestState(rid, seq, self.now_ms())
            self.requests[rid] = st
            return st

    # ---------------------------------------------------------------- status
    def transition(self, rid: str, new: str) -> None:
        with self._lock:
            st = self.requests[rid]
            if new not in ALLOWED[st.status]:
                self._violation("illegal_transition", rid,
                                f"{rid}: {st.status} -> {new} is not allowed")
            st.status = new
            st.history.append(new)

    def status(self, rid: str) -> str:
        return self.requests[rid].status

    def record_stage(self, rid: str, stage: str, status: str, start_ms: float,
                     note: str = "") -> StageEvent:
        ev = StageEvent(request_id=rid, stage_instance=f"{rid}/{STAGE_ID[stage]}", stage=stage,
                        status=status, start_ms=start_ms, end_ms=self.now_ms(), note=note)
        with self._lock:
            self.requests[rid].events.append(ev)
        return ev

    # ---------------------------------------------------------------- dispatch ledger
    def issue(self, work_item_id: str) -> None:
        with self._lock:
            if work_item_id in self._issued:
                self._violation("duplicate_dispatch", work_item_id,
                                f"work item {work_item_id} was already dispatched")
            self._issued.add(work_item_id)

    def start_item(self, work_item_id: str) -> None:
        with self._lock:
            if work_item_id not in self._issued:
                self._violation("duplicate_dispatch", work_item_id,
                                f"work item {work_item_id} was never dispatched")
            if work_item_id in self._started:
                self._violation("duplicate_dispatch", work_item_id,
                                f"work item {work_item_id} already started")
            self._started.add(work_item_id)

    def finish_item(self, work_item_id: str) -> None:
        with self._lock:
            if work_item_id in self._finished:
                self._violation("duplicate_completion", work_item_id,
                                f"work item {work_item_id} already has a result")
            self._finished.add(work_item_id)

    # ---------------------------------------------------------------- completion (write-once)
    def complete(self, response: PipelineResponse) -> None:
        with self._out_cv:
            st = self.requests[response.request_id]
            if st.response is not None:
                self._violation("duplicate_completion", response.request_id,
                                f"{response.request_id} already has a final response")
            self.transition(response.request_id, "completed")
            st.response = response
            st.completed_ms = self.now_ms()
            # in-order output buffer: release every consecutive completed request
            while True:
                nxt = next((s for s in self.requests.values() if s.seq == self._next_out), None)
                if nxt is None or nxt.response is None:
                    break
                self._out.append(nxt.response)
                self._next_out += 1
            self._out_cv.notify_all()

    def wait_all(self, n: int, timeout_s: float) -> list[PipelineResponse]:
        deadline = time.perf_counter() + timeout_s
        with self._out_cv:
            while len(self._out) < n:
                left = deadline - time.perf_counter()
                if left <= 0:
                    break
                self._out_cv.wait(left)
            return list(self._out)

    # ---------------------------------------------------------------- helpers
    def _violation(self, code: str, ident: str, message: str):
        self.violations.append({"code": code, "id": ident, "message": message,
                                "at_ms": self.now_ms()})
        raise PipelineViolation(code, message)
