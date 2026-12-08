"""
Filename: resources.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15

SHARED-RESOURCE COORDINATION.

When two requests are in the pipeline at the same time, their work items can
need the same capability at the same moment. That is a structural conflict
(Module 16.3): one resource, two users. The ResourceManager is the arbiter.

    resource          capacity   used by                          why limited
    ---------------   --------   ------------------------------   ---------------------------------
    student_db        1          Database Search agent            one connection slot to PostgreSQL
    file_stats_tool   1          Code Analysis agent (C binary)   one copy of the Project 07 tool
    samples_store     2          Code Analysis agent (reads)      read-only folder, 2 readers at once
    routing_log       1          S5 synthesize (append)           one writer, or lines would interleave

Rules (Project 15 "basic conflict coordination"; Project 16 adds explicit
hazard detection on top of this):
  1. A work item claims ALL its resources before it runs, always in the fixed
     order of RESOURCE_ORDER. Same order for everyone -> no circular wait,
     so no deadlock.
  2. If a resource is busy, the work item WAITS (stall). The wait time and the
     holder are recorded as a ResourceWait (evidence of the conflict).
  3. A wait longer than `timeout_s` gives up: the work item fails with
     stage_timeout instead of hanging the pipeline.
  4. Resources are released in a `finally` block, even if the agent fails.

Project 16 (STRUCTURAL HAZARDS) replaces the plain semaphores with an explicit
arbiter:
  5. DETECT BEFORE ACCESS: when an item asks for a resource that is at capacity,
     a structural HazardEvent (kind resource_busy, with the current holder) is
     recorded BEFORE the item can touch the resource.
  6. RESOLVE BY STALL, OLDEST FIRST: waiters are granted in priority order
     (lowest admission seq, then lowest plan step), not in random thread order,
     so an older request is never starved by younger ones (like in-order issue).
  7. CONTROL HAS PRIORITY: a waiting item whose path became stale (amend/cancel)
     stops waiting at once (ClaimAborted) and never touches the resource.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

from korra_pipeline.contracts import ResourceWait

RESOURCE_ORDER = ("student_db", "file_stats_tool", "samples_store", "routing_log")
DEFAULT_CAPACITY = {"student_db": 1, "file_stats_tool": 1, "samples_store": 2, "routing_log": 1}


class ResourceTimeout(Exception):
    def __init__(self, resource: str, waited_ms: float):
        super().__init__(f"waited {waited_ms:.0f} ms for {resource}")
        self.resource, self.waited_ms = resource, waited_ms


class ClaimAborted(Exception):
    """P16: the item's path became stale while it waited (control hazard wins)."""

    def __init__(self, resource: str, waited_ms: float):
        super().__init__(f"stopped waiting for {resource} after {waited_ms:.0f} ms: path is stale")
        self.resource, self.waited_ms = resource, waited_ms


class ResourceManager:
    def __init__(self, capacity: dict[str, int] | None = None, timeout_s: float = 10.0,
                 hazards=None):
        self.capacity = {**DEFAULT_CAPACITY, **(capacity or {})}
        self.timeout_s = timeout_s
        self.hazards = hazards                                 # HazardUnit (P16)
        self._lock = threading.Condition(threading.Lock())
        self._holders: dict[str, list[str]] = {r: [] for r in self.capacity}
        self._waiting: dict[str, list[tuple]] = {r: [] for r in self.capacity}  # (prio, owner)
        self._in_use = {r: 0 for r in self.capacity}
        self.max_in_use = {r: 0 for r in self.capacity}      # never exceeds capacity
        self.waits: list[ResourceWait] = []
        self.uses = {r: 0 for r in self.capacity}
        self.grant_log: list[tuple] = []                       # (resource, owner, prio, ms) in grant order

    @staticmethod
    def ordered(resources) -> list[str]:
        return sorted(set(resources), key=RESOURCE_ORDER.index)

    def in_use(self) -> dict:
        with self._lock:
            return dict(self._in_use)

    def _can_grant(self, resource, prio) -> bool:
        if self._in_use[resource] >= self.capacity[resource]:
            return False
        waiting = sorted(self._waiting[resource])
        return not waiting or waiting[0][0] >= prio            # oldest waiter goes first

    def _acquire(self, resource: str, request_id: str, owner: str, prio, abort, stage,
                 epoch) -> ResourceWait | None:
        ev = None
        with self._lock:
            if self._can_grant(resource, prio):
                wait = None
            else:
                holder = (self._holders[resource] or [None])[0]
                if self.hazards is not None:                   # detected BEFORE any access
                    ev = self.hazards.detect(
                        "structural", "resource_busy", request_id, stage, epoch=epoch,
                        work_item=owner, resource=resource, other=holder,
                        note=f"{resource} at capacity {self.capacity[resource]} "
                             f"({self._in_use[resource]} in use, held by {holder})")
                entry = (prio, owner)
                self._waiting[resource].append(entry)
                t0 = time.perf_counter()
                deadline = t0 + self.timeout_s
                try:
                    while not self._can_grant(resource, prio):
                        if abort is not None and abort():
                            ms = (time.perf_counter() - t0) * 1000
                            if ev is not None:
                                self.hazards.resolve(ev, "stall", cost_ms=ms,
                                                     note="wait abandoned: path became stale")
                            raise ClaimAborted(resource, ms)
                        left = deadline - time.perf_counter()
                        if left <= 0:
                            ms = (time.perf_counter() - t0) * 1000
                            if ev is not None:
                                self.hazards.resolve(ev, "timeout_release", cost_ms=ms,
                                                     note=f"gave up after {ms:.0f} ms")
                            raise ResourceTimeout(resource, ms)
                        self._lock.wait(min(left, 0.02))
                finally:
                    self._waiting[resource].remove(entry)
                    self._lock.notify_all()
                wait = ResourceWait(request_id=request_id, work_item=owner, resource=resource,
                                    waited_ms=round((time.perf_counter() - t0) * 1000, 2),
                                    holder=holder)
            self._holders[resource].append(owner)
            self._in_use[resource] += 1
            self.uses[resource] += 1
            self.grant_log.append((resource, owner, prio,
                                   self.hazards._clock() if self.hazards is not None else 0.0))
            self.max_in_use[resource] = max(self.max_in_use[resource], self._in_use[resource])
            if self._in_use[resource] > self.capacity[resource]:       # must never happen
                raise RuntimeError(f"{resource} over capacity")
            if wait:
                self.waits.append(wait)
        if ev is not None:
            self.hazards.resolve(ev, "stall", cost_ms=wait.waited_ms,
                                 note=f"granted after {wait.waited_ms:.0f} ms (oldest first)")
        if self.hazards is not None:
            self.hazards.signal(f"granted:{owner}:{resource}")
        return wait

    def _release(self, resource: str, owner: str) -> None:
        with self._lock:
            self._holders[resource].remove(owner)
            self._in_use[resource] -= 1
            self._lock.notify_all()
        if self.hazards is not None:
            self.hazards.signal(f"released:{owner}:{resource}")

    @contextmanager
    def claim(self, resources, request_id: str, owner: str, *, prio=(10 ** 9, 0), abort=None,
              stage: str = "process", epoch: int = 0):
        """Hold every resource in `resources` (fixed global order) for the with-block.
        Yields the list of ResourceWait records produced while acquiring.
        prio  (seq, step): lower = older = served first when the resource frees up
        abort callable: True -> stop waiting (control hazard), raises ClaimAborted"""
        held, waits = [], []
        try:
            for r in self.ordered(resources):
                w = self._acquire(r, request_id, owner, prio, abort, stage, epoch)
                held.append(r)
                if w:
                    waits.append(w)
            yield waits
        finally:
            for r in reversed(held):
                self._release(r, owner)

    def wait_idle(self, timeout_s: float = 5.0) -> bool:
        """Wait until no resource is held (late workers of timed-out items let go)."""
        deadline = time.perf_counter() + timeout_s
        with self._lock:
            while any(self._in_use.values()):
                left = deadline - time.perf_counter()
                if left <= 0:
                    return False
                self._lock.wait(min(left, 0.05))
            return True

    def summary(self) -> dict:
        per = {}
        for r in self.capacity:
            ws = [w.waited_ms for w in self.waits if w.resource == r]
            per[r] = {"capacity": self.capacity[r], "uses": self.uses[r],
                      "max_in_use": self.max_in_use[r], "conflicts": len(ws),
                      "total_wait_ms": round(sum(ws), 1)}
        return per
