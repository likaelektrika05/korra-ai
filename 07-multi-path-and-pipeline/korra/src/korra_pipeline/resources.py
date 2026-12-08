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


class ResourceManager:
    def __init__(self, capacity: dict[str, int] | None = None, timeout_s: float = 10.0):
        self.capacity = {**DEFAULT_CAPACITY, **(capacity or {})}
        self.timeout_s = timeout_s
        self._sem = {r: threading.BoundedSemaphore(n) for r, n in self.capacity.items()}
        self._lock = threading.Lock()
        self._holders: dict[str, list[str]] = {r: [] for r in self.capacity}
        self._in_use = {r: 0 for r in self.capacity}
        self.max_in_use = {r: 0 for r in self.capacity}      # never exceeds capacity
        self.waits: list[ResourceWait] = []
        self.uses = {r: 0 for r in self.capacity}

    @staticmethod
    def ordered(resources) -> list[str]:
        return sorted(set(resources), key=RESOURCE_ORDER.index)

    def _acquire(self, resource: str, request_id: str, owner: str) -> ResourceWait | None:
        sem = self._sem[resource]
        if sem.acquire(blocking=False):
            wait = None
        else:
            with self._lock:
                holder = (self._holders[resource] or [None])[0]
            t0 = time.perf_counter()
            if not sem.acquire(timeout=self.timeout_s):
                raise ResourceTimeout(resource, (time.perf_counter() - t0) * 1000)
            wait = ResourceWait(request_id=request_id, work_item=owner, resource=resource,
                                waited_ms=round((time.perf_counter() - t0) * 1000, 2),
                                holder=holder)
        with self._lock:
            self._holders[resource].append(owner)
            self._in_use[resource] += 1
            self.uses[resource] += 1
            self.max_in_use[resource] = max(self.max_in_use[resource], self._in_use[resource])
            if self._in_use[resource] > self.capacity[resource]:       # must never happen
                raise RuntimeError(f"{resource} over capacity")
            if wait:
                self.waits.append(wait)
        return wait

    def _release(self, resource: str, owner: str) -> None:
        with self._lock:
            self._holders[resource].remove(owner)
            self._in_use[resource] -= 1
        self._sem[resource].release()

    @contextmanager
    def claim(self, resources, request_id: str, owner: str):
        """Hold every resource in `resources` (fixed global order) for the with-block.
        Yields the list of ResourceWait records produced while acquiring."""
        held, waits = [], []
        try:
            for r in self.ordered(resources):
                w = self._acquire(r, request_id, owner)
                held.append(r)
                if w:
                    waits.append(w)
            yield waits
        finally:
            for r in reversed(held):
                self._release(r, owner)

    def summary(self) -> dict:
        per = {}
        for r in self.capacity:
            ws = [w.waited_ms for w in self.waits if w.resource == r]
            per[r] = {"capacity": self.capacity[r], "uses": self.uses[r],
                      "max_in_use": self.max_in_use[r], "conflicts": len(ws),
                      "total_wait_ms": round(sum(ws), 1)}
        return per
