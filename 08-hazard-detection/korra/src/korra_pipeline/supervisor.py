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

Project 16 (control hazards) adds:
  * path epoch  every request has a path_epoch (0 at admission). amend() changes the
                request text in flight and bumps the epoch; every record and work
                item carries the epoch it was made under, so work from an old path
                is recognised as STALE wherever it shows up.
  * cancel      cancel() marks the request cancelled; stalled items wake up and quit.
  * commit point S5 calls begin_commit() after its last control check. From then on
                amend()/cancel() are refused ("too late"), so a response is never
                built from one path while the caller already switched to another.
  * squash      squash_item() ends an issued work item WITHOUT a result. An item ends
                exactly once: finished OR squashed. A late result from a squashed item
                is refused by finish_item() (no duplicate or stale effect).
"""

from __future__ import annotations

import secrets
import threading
import time

from korra_pipeline.contracts import STAGE_ID, PipelineResponse, StageEvent

ALLOWED = {
    "received": {"validated", "rejected", "failed", "cancelled"},
    "validated": {"classified", "rejected", "failed", "redirected", "cancelled"},
    "classified": {"dispatched", "rejected", "failed", "redirected", "cancelled"},
    "dispatched": {"processed", "failed", "redirected", "cancelled"},
    "processed": {"completed", "redirected", "cancelled"},
    "rejected": {"completed", "redirected", "cancelled"},
    "failed": {"completed", "cancelled"},
    # P16: an amended request is classified again (new path epoch)
    "redirected": {"classified", "rejected", "failed", "cancelled"},
    "cancelled": {"completed"},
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
        # P16 control state
        self.epoch = 0
        self.texts = {0: None}                 # path epoch -> request text for that path
        self.cancelled = threading.Event()
        self.committing = False
        self.amends: list[dict] = []


class Supervisor:
    def __init__(self):
        self._lock = threading.RLock()
        self._t0 = time.perf_counter()
        self._seq = 0
        self.requests: dict[str, RequestState] = {}
        self._issued: set[str] = set()
        self._started: set[str] = set()
        self._finished: set[str] = set()
        self._squashed: set[str] = set()
        self.result_owner: dict[str, list[str]] = {}   # rid -> work items whose results S5 used
        self.hazards = None                            # HazardUnit (set by the pipeline)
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
                     note: str = "", epoch: int | None = None) -> StageEvent:
        ep = self.requests[rid].epoch if epoch is None else epoch   # P16: replayed stage, own id
        inst = f"{rid}/{STAGE_ID[stage]}" if ep == 0 else f"{rid}/e{ep}.{STAGE_ID[stage]}"
        ev = StageEvent(request_id=rid, stage_instance=inst, stage=stage,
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
            if work_item_id in self._squashed:
                self._violation("stale_completion", work_item_id,
                                f"work item {work_item_id} was squashed; its late result is refused")
            self._finished.add(work_item_id)

    def squash_item(self, work_item_id: str) -> bool:
        """P16: end an issued item without a result (flushed / stale path). Once only;
        an item that already finished cannot be squashed (its result stays committed)."""
        with self._lock:
            if work_item_id in self._finished or work_item_id in self._squashed:
                return False
            self._squashed.add(work_item_id)
            if self.hazards is not None:
                self.hazards.squashed.add(work_item_id)
            return True

    def is_squashed(self, work_item_id: str) -> bool:
        with self._lock:
            return work_item_id in self._squashed

    def ledger(self):
        with self._lock:
            return set(self._issued), set(self._finished), set(self._squashed)

    # ---------------------------------------------------------------- P16 control state
    def set_text(self, rid: str, epoch: int, text: str) -> None:
        with self._lock:
            self.requests[rid].texts.setdefault(epoch, text)

    def epoch(self, rid: str) -> int:
        with self._lock:
            return self.requests[rid].epoch

    def text_for(self, rid: str, epoch: int):
        with self._lock:
            return self.requests[rid].texts.get(epoch)

    def amend(self, rid: str, text: str) -> tuple[bool, str]:
        """The caller changes the request while it is in flight (control hazard source)."""
        with self._lock:
            st = self.requests[rid]
            if st.response is not None or st.committing:
                st.amends.append({"text": text, "accepted": False, "at_ms": self.now_ms()})
                return False, "amend_too_late: the response is already being committed"
            if st.cancelled.is_set():
                return False, "amend_refused: the request was cancelled"
            st.epoch += 1
            st.texts[st.epoch] = text
            st.amends.append({"text": text, "accepted": True, "epoch": st.epoch,
                              "at_ms": self.now_ms()})
        if self.hazards is not None:
            self.hazards.wake()
            self.hazards.signal(f"amended:{rid}")
        return True, f"accepted as path epoch {st.epoch}"

    def cancel(self, rid: str) -> tuple[bool, str]:
        with self._lock:
            st = self.requests[rid]
            if st.response is not None or st.committing:
                return False, "cancel_too_late: the response is already being committed"
            st.cancelled.set()
        if self.hazards is not None:
            self.hazards.wake()
            self.hazards.signal(f"cancelled:{rid}")
        return True, "cancel accepted"

    def is_cancelled(self, rid: str) -> bool:
        return self.requests[rid].cancelled.is_set()

    def begin_commit(self, rid: str, epoch: int) -> bool:
        """S5 commit point: atomically check the path is still current and close it to
        amend/cancel. False -> the caller changed the path; S5 must not commit this one."""
        with self._lock:
            st = self.requests[rid]
            if st.epoch != epoch or st.cancelled.is_set():
                return False
            st.committing = True
        if self.hazards is not None:
            self.hazards.signal(f"committing:{rid}")
        return True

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
