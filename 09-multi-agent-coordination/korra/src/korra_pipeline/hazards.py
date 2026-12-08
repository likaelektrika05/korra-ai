"""
Filename: hazards.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 16 (Korra: Hazard Detection and Resolution)

THE HAZARD UNIT (analogy: the hazard detection unit + forwarding unit + scoreboard
of a pipelined CPU).

Project 15 already kept overlapped requests from corrupting each other, but it did
it implicitly (a semaphore blocked, a for-loop ran the producer first, the route was
fixed before dispatch). Project 16 makes every unsafe condition an explicit,
recorded CONTROL EVENT: it is detected *before* the unsafe access or completion,
given a class and a priority, resolved with a named strategy, and written into the
request's trace.

    class        what can go wrong in Korra                       detected where
    ----------   ----------------------------------------------   -----------------------------
    structural   two work items want one capacity-limited         ResourceManager, before the
                 resource (student_db, C tool, samples, log)      grant (holder is known)
    data         a consumer item needs a producer item's value     Scoreboard, before the
                 that is not available (or never will be)          consumer's agent call
    control      the selected path is unresolved, or changes      every stage entry S2..S5, S4
                 (amend / cancel) after work was issued            issue + completion, S5 commit

PRIORITY when several apply to the same work item:  control (1) > data (2) > structural (3).
A stale-path item is squashed before it can wait for a producer, and an item never claims
a shared resource before its input operands are ready (no resource held while stalled on data).

The unit also exposes named SIGNALS ("issued:<wid>", "granted:<wid>:<resource>",
"detected:<class>:<rid>", "stage:<stage>:<rid>", ...). The deterministic hazard
scenarios wait on them (for example: amend request Q-H5 exactly when its first work
item has been granted student_db), so every hazard is reproduced the same way on
every run, without depending on thread timing luck.
"""

from __future__ import annotations

import threading
import time

from korra_pipeline.contracts import HAZARD_PRIORITY, HazardEvent


class HazardUnit:
    def __init__(self, clock):
        self._clock = clock                      # Supervisor.now_ms
        self._lock = threading.RLock()
        self._n = 0
        self.events: list[HazardEvent] = []
        self.by_request: dict[str, list[HazardEvent]] = {}
        self._signals: dict[str, threading.Event] = {}
        self.signal_ms: dict[str, float] = {}     # first time each signal fired (ordering proofs)
        # ---- scoreboard (data hazards): one entry per (producer work item)
        self._sb_cv = threading.Condition(self._lock)
        self._pending: dict[str, dict] = {}      # producer wid -> {"rid", "epoch"}
        self._latch: dict[str, dict] = {}        # producer wid -> {"result", "ok", "t_pub", "t_commit"}
        self.squashed: set[str] = set()
        self.retries = 0

    # ================================================================ events
    def detect(self, hazard_class: str, kind: str, request_id: str, stage: str, *,
               epoch: int = 0, work_item: str | None = None, resource: str | None = None,
               other: str | None = None, note: str = "") -> HazardEvent:
        with self._lock:
            self._n += 1
            ev = HazardEvent(hazard_id=f"H-{self._n:03d}", hazard_class=hazard_class, kind=kind,
                             priority=HAZARD_PRIORITY[hazard_class], request_id=request_id,
                             stage=stage, epoch=epoch, work_item=work_item, resource=resource,
                             other=other, detected_ms=self._clock(), note=note)
            self.events.append(ev)
            self.by_request.setdefault(request_id, []).append(ev)
        self.signal(f"detected:{hazard_class}:{request_id}")
        self.signal(f"detected:{kind}:{request_id}")
        return ev

    def resolve(self, ev: HazardEvent, resolution: str, *, cost_ms: float | None = None,
                note: str = "") -> HazardEvent:
        with self._lock:
            ev.resolved_ms = self._clock()
            ev.resolution = resolution
            ev.cost_ms = round(cost_ms if cost_ms is not None
                               else ev.resolved_ms - ev.detected_ms, 2)
            if note:
                ev.note = (ev.note + "; " + note).strip("; ")
        self.signal(f"resolved:{ev.hazard_class}:{ev.request_id}")
        return ev

    def for_request(self, rid: str) -> list[HazardEvent]:
        with self._lock:
            return list(self.by_request.get(rid, []))

    # ================================================================ signals (deterministic tests)
    def _sig(self, name: str) -> threading.Event:
        with self._lock:
            return self._signals.setdefault(name, threading.Event())

    def signal(self, name: str) -> None:
        with self._lock:
            self.signal_ms.setdefault(name, self._clock())
        self._sig(name).set()

    def wait_signal(self, name: str, timeout_s: float = 5.0) -> bool:
        return self._sig(name).wait(timeout_s)

    def seen(self, name: str) -> bool:
        return self._sig(name).is_set()

    # ================================================================ scoreboard (data hazards)
    def register_producers(self, rid: str, epoch: int, producers: list[str]) -> None:
        """S4 issue: every item that some other item depends on gets a pending entry."""
        with self._sb_cv:
            for wid in producers:
                self._pending[wid] = {"rid": rid, "epoch": epoch}

    def publish(self, wid: str, result, ok: bool) -> None:
        """Producer finished: its value is in the output latch (forwardable now)."""
        with self._sb_cv:
            self._latch[wid] = {"result": result, "ok": ok, "t_pub": time.perf_counter(),
                                "t_commit": None}
            self._sb_cv.notify_all()
        self.signal(f"published:{wid}")

    def commit(self, wid: str) -> None:
        """Producer result written into the request's result slots (architecturally visible)."""
        with self._sb_cv:
            if wid in self._latch:
                self._latch[wid]["t_commit"] = time.perf_counter()
            self._pending.pop(wid, None)
            self._sb_cv.notify_all()

    def kill_producer(self, wid: str) -> None:
        """Producer will never produce (timed out, squashed): release its consumers."""
        with self._sb_cv:
            self._latch.setdefault(wid, {"result": None, "ok": False, "t_pub": time.perf_counter(),
                                         "t_commit": time.perf_counter()})
            self._pending.pop(wid, None)
            self._sb_cv.notify_all()

    def producer_state(self, wid: str) -> str:
        with self._sb_cv:
            if wid in self._latch:
                return "committed" if self._latch[wid]["t_commit"] else "published"
            return "pending" if wid in self._pending else "unknown"

    def wait_producer(self, wid: str, forwarding: bool, timeout_s: float, abort) -> dict | None:
        """Block the consumer until the producer's value can be read.
        forwarding=True  -> as soon as it is published (bypass)
        forwarding=False -> only once it is committed (write-back first)
        abort() -> True stops the wait (control hazard has priority)."""
        deadline = time.perf_counter() + timeout_s
        with self._sb_cv:
            while True:
                ent = self._latch.get(wid)
                if ent is not None and (forwarding or ent["t_commit"] is not None):
                    return ent
                if abort():
                    return None
                left = deadline - time.perf_counter()
                if left <= 0:
                    return None
                self._sb_cv.wait(min(left, 0.02))

    def wake(self) -> None:
        with self._sb_cv:
            self._sb_cv.notify_all()

    def clear_request(self, rid: str, epoch: int | None = None) -> None:
        """Flush / finish: drop every scoreboard entry of this request (or of one old epoch)."""
        with self._sb_cv:
            for wid in [w for w, e in self._pending.items()
                        if e["rid"] == rid and (epoch is None or e["epoch"] == epoch)]:
                self._pending.pop(wid, None)
            self._sb_cv.notify_all()

    def pending_entries(self) -> list[str]:
        with self._sb_cv:
            return sorted(self._pending)

    # ================================================================ summary
    def summary(self) -> dict:
        with self._lock:
            out: dict = {"total": len(self.events), "by_class": {}, "by_kind": {},
                         "by_resolution": {}, "cost_ms_by_class": {}, "squashed_items":
                         len(self.squashed), "decision_retries": self.retries}
            for e in self.events:
                out["by_class"][e.hazard_class] = out["by_class"].get(e.hazard_class, 0) + 1
                out["by_kind"][e.kind] = out["by_kind"].get(e.kind, 0) + 1
                out["by_resolution"][e.resolution] = out["by_resolution"].get(e.resolution, 0) + 1
                out["cost_ms_by_class"][e.hazard_class] = round(
                    out["cost_ms_by_class"].get(e.hazard_class, 0) + e.cost_ms, 1)
            return out


def check_invariants(sup, res, hu: HazardUnit, responses) -> dict:
    """RECOVERY CHECK: after any conflict, flush or failure the pipeline must end in a
    consistent state. Returns {name: (ok, detail)}."""
    inv = {}
    held = {r: n for r, n in res.in_use().items() if n}
    inv["resources_released"] = (not held, f"in use after the batch: {held or 'none'}")
    over = {r: m for r, m in res.max_in_use.items() if m > res.capacity[r]}
    inv["capacity_never_exceeded"] = (not over, f"max in use {res.max_in_use}")
    pend = hu.pending_entries()
    inv["scoreboard_empty"] = (not pend, f"pending producers: {pend or 'none'}")
    issued, finished, squashed = sup.ledger()
    both = finished & squashed
    loose = issued - finished - squashed
    inv["every_item_ends_once"] = (not both and not loose,
                                   f"issued {len(issued)}, finished {len(finished)}, squashed "
                                   f"{len(squashed)}, both {sorted(both) or 'none'}, "
                                   f"neither {sorted(loose) or 'none'}")
    ids = [r.request_id for r in responses]
    inv["one_response_per_request"] = (len(ids) == len(set(ids)) == len(sup.requests),
                                       f"{len(ids)} responses for {len(sup.requests)} requests")
    stale = []
    for r in responses:
        ep = r.pipeline.path_epoch
        for wid in sup.result_owner.get(r.request_id, []):     # results S5 actually used
            if _epoch_of(wid) != ep or wid in r.pipeline.squashed_items:
                stale.append(wid)
    inv["no_stale_result_in_answer"] = (not stale, f"stale results used: {stale or 'none'}")
    unresolved = [e.hazard_id for e in hu.events if e.resolution == "pending"]
    inv["every_hazard_resolved"] = (not unresolved, f"unresolved: {unresolved or 'none'}")
    return inv


def _epoch_of(work_item_id: str) -> int:
    """'<rid>/S4/w1' -> 0, '<rid>/S4/e2.w1' -> 2"""
    last = work_item_id.rsplit("/", 1)[-1]
    return int(last[1:].split(".")[0]) if last.startswith("e") else 0
