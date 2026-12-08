"""
Filename: blackboard.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17, Section 3 (synchronization, shared state)

THE SHARED STATE of a job (analogy: shared memory of a multicore processor).

Every agent task that finishes writes what it learned into one shared structure, so
the final aggregate can report, for example, "COMPE475 exists, is referenced by
enrollment_check.py and has 3 enrolled students" no matter which agent saw it first.

    facts      key -> {field: Candidate(value, rank, task_id)}
               course:<CODE>, student:<email>, file:<name>
    counters   tasks_committed, records_read, files_analyzed, references_found
    version    increases by one on every commit (a logical clock for stale-read checks)

THE PROTECTION RULES
  1. CRITICAL SECTION. Every update happens under one mutex (self.lock). A
     read-modify-write of a counter (load, add, store) is never interleaved with
     another one, so no update is lost. The UNSAFE mode (tests only) does the same
     read-modify-write without the lock and with a short gap between the load and the
     store, which reproduces the lost-update race on purpose (scenario M11).
  2. ATOMIC COMMIT POINT. A task's result becomes visible in ONE step, try_commit():
     under the lock it checks the task's token is still live, marks it committed and
     applies all its facts and counters. The coordinator's timeout and cancel go
     through revoke(), under the same lock. So for every attempt exactly one of
     "committed" or "revoked" wins: a result can never be committed after its task
     timed out or was cancelled, and never twice (no duplicate completion).
  3. REDUCER FOR CONFLICTING UPDATES. Two agents can report the same field with
     different values (the code agent saw COMPE475 in a file, the database agent
     says whether it exists). The winner of a field is chosen by a fixed rule, not by
     arrival order:
         higher source rank wins   verified database (3) > database (2) > code (1)
         equal rank -> the smaller task id wins
     List fields (referenced_by) are merged as a sorted union. The rule is
     commutative and associative, so ANY commit order gives the same final state.
  4. LOCK HIERARCHY (no deadlock). Shared resources (student_db, C tool, samples,
     routing log) are claimed in the fixed Project 15 order and RELEASED before a
     task commits. The blackboard lock is a leaf lock: nothing else is ever acquired
     while holding it, and it is never held while waiting for a resource, a queue
     or another thread.
"""

from __future__ import annotations

import threading
import time

SOURCE_RANK = {"verified": 3, "database": 2, "code": 1}
LIST_FIELDS = ("referenced_by",)


class TaskToken:
    """One per (task, attempt). live -> committed | revoked, decided under the lock."""
    __slots__ = ("task_id", "attempt", "state", "event", "why")

    def __init__(self, task_id: str, attempt: int):
        self.task_id, self.attempt = task_id, attempt
        self.state = "live"
        self.event = threading.Event()        # set when revoked: wakes cooperative waits
        self.why = ""

    def revoked(self) -> bool:
        return self.state == "revoked"


class Blackboard:
    def __init__(self, safe: bool = True, rmw_gap_s: float = 0.002):
        self.safe = safe
        self.rmw_gap_s = rmw_gap_s
        self.lock = threading.Lock()
        self.version = 0
        self.facts: dict[str, dict[str, tuple]] = {}
        self.counters = {"tasks_committed": 0, "records_read": 0, "files_analyzed": 0,
                         "references_found": 0}
        self.expected = dict(self.counters)    # what the counters MUST be (computed under lock)
        self.commits: list[tuple[str, int, int]] = []    # (task_id, attempt, version)
        self.refused: list[tuple[str, int, str]] = []    # commits refused (late / duplicate)
        self.closed: list[tuple[str, int]] = []          # error attempts closed, not published
        self.conflicts: list[dict] = []                  # reducer decisions with 2 values
        self.lock_wait_ms = 0.0
        self.lock_acquisitions = 0

    # ---------------------------------------------------------------- locking
    def _enter(self) -> None:
        t = time.perf_counter()
        self.lock.acquire()
        self.lock_wait_ms += (time.perf_counter() - t) * 1000
        self.lock_acquisitions += 1

    # ---------------------------------------------------------------- reducer
    @staticmethod
    def reduce(old: tuple | None, new: tuple) -> tuple:
        """Candidate = (value, rank, task_id). Deterministic winner, order-independent."""
        if old is None:
            return new
        if (new[1], _neg(new[2])) > (old[1], _neg(old[2])):
            return new
        return old

    def _apply_fact(self, key: str, field: str, value, rank: int, task_id: str) -> None:
        entry = self.facts.setdefault(key, {})
        if field in LIST_FIELDS:
            cur = entry.get(field, ((), 0, ""))[0]
            merged = tuple(sorted(set(cur) | set(value)))
            entry[field] = (merged, max(rank, entry.get(field, ((), 0, ""))[1]), "")
            return
        old = entry.get(field)
        win = self.reduce(old, (value, rank, task_id))
        if old is not None and old[0] != value:
            self.conflicts.append({"key": key, "field": field,
                                   "values": sorted([(old[2], repr(old[0])), (task_id, repr(value))]),
                                   "winner": win[2]})
        entry[field] = win

    # ---------------------------------------------------------------- commit / revoke
    def try_commit(self, token: TaskToken, facts: list[tuple], counters: dict[str, int],
                   publish: bool = True):
        """Atomic commit point. facts: [(key, field, value, source)]. Returns (ok, version, why).
        publish=False (an error result): the attempt is CLOSED (so a timeout can no longer
        revoke it) but nothing is published and no version is used."""
        self._enter()
        try:
            if token.state != "live":
                why = "late: task already " + ("timed out / cancelled" if token.revoked()
                                               else "committed")
                self.refused.append((token.task_id, token.attempt, why))
                return False, None, why
            token.state = "committed"
            if not publish:
                self.closed.append((token.task_id, token.attempt))
                return True, None, ""
            self.version += 1
            for key, field, value, source in facts:
                self._apply_fact(key, field, value, SOURCE_RANK[source], token.task_id)
            for k, d in counters.items():
                self.expected[k] += d
            if self.safe:
                for k, d in counters.items():
                    self.counters[k] += d
            self.commits.append((token.task_id, token.attempt, self.version))
            version = self.version
        finally:
            self.lock.release()
        if not self.safe:                               # UNSAFE (test only): racy RMW
            for k, d in counters.items():
                self.unsafe_add(k, d)
        return True, version, ""

    def unsafe_add(self, key: str, delta: int) -> None:
        v = self.counters[key]              # load
        time.sleep(self.rmw_gap_s)          # another thread can load the same old value
        self.counters[key] = v + delta      # store: may overwrite the other thread's update

    def safe_add(self, key: str, delta: int) -> None:
        self._enter()
        try:
            v = self.counters[key]
            time.sleep(self.rmw_gap_s)      # same gap, but inside the critical section
            self.counters[key] = v + delta
        finally:
            self.lock.release()

    def revoke(self, token: TaskToken, why: str) -> bool:
        """Timeout / cancel. False if the task already committed (it finished in time)."""
        self._enter()
        try:
            if token.state != "live":
                return False
            token.state, token.why = "revoked", why
        finally:
            self.lock.release()
        token.event.set()
        return True

    # ---------------------------------------------------------------- reading
    def read(self) -> tuple[int, dict]:
        """Consistent snapshot (version, facts) taken under the lock: never a torn read."""
        self._enter()
        try:
            return self.version, {k: {f: c[0] for f, c in v.items()} for k, v in self.facts.items()}
        finally:
            self.lock.release()

    def snapshot(self) -> dict:
        _, facts = self.read()
        norm = {k: {f: (list(v) if isinstance(v, tuple) else v) for f, v in sorted(fs.items())}
                for k, fs in sorted(facts.items())}
        return {"facts": norm, "counters": dict(sorted(self.counters.items()))}

    def lost_updates(self) -> dict[str, int]:
        return {k: self.expected[k] - self.counters[k] for k in self.counters
                if self.expected[k] != self.counters[k]}


def _neg(task_id: str) -> tuple:
    """Smaller task id must compare as LARGER (it wins ties)."""
    return tuple(-ord(c) for c in task_id)


# ==================================================================== facts per result
def facts_from(spec, result) -> tuple[list[tuple], dict[str, int]]:
    """What a successful agent result contributes to the shared state."""
    facts, cnt = [], {"tasks_committed": 1}
    d = result.data or {}
    op = spec.operation
    if spec.agent == "database":
        rows = 0
        for c in d.get("courses", []) if op == "list_courses" else []:
            facts.append((f"course:{c['course_code'].upper()}", "exists", True, "database"))
            facts.append((f"course:{c['course_code'].upper()}", "name", c.get("course_name"), "database"))
            rows += 1
        if op == "get_course" and d.get("course"):
            c = d["course"]
            facts.append((f"course:{c['course_code'].upper()}", "exists", True, "database"))
            facts.append((f"course:{c['course_code'].upper()}", "name", c.get("course_name"), "database"))
            rows += 1
        if op == "course_roster":
            code = str(spec.params.get("course_code", "")).upper()
            studs = d.get("students") or d.get("roster") or []
            facts.append((f"course:{code}", "exists", True, "database"))
            facts.append((f"course:{code}", "enrolled", len(studs), "database"))
            if d.get("course_name"):
                facts.append((f"course:{code}", "name", d["course_name"], "database"))
            rows += len(studs)
        if op == "verify_references":
            for c in d.get("courses", []):
                facts.append((f"course:{c['course_code']}", "exists", bool(c["exists"]), "verified"))
                if c.get("course_name"):
                    facts.append((f"course:{c['course_code']}", "name", c["course_name"], "verified"))
            for s in d.get("students", []):
                facts.append((f"student:{s['email']}", "exists", bool(s["exists"]), "verified"))
            rows += len(d.get("courses", [])) + len(d.get("students", []))
        if op in ("list_students", "get_student", "find_student"):
            rows += len(d.get("students", [])) or (1 if d.get("student") else 0)
        cnt["records_read"] = rows
    else:
        src = str(d.get("source") or spec.params.get("file") or "inline").replace("samples/", "")
        cnt["files_analyzed"] = 1
        facts.append((f"file:{src}", "analyzed_by", spec.task_id, "code"))
        if op == "extract_references":
            for c in d.get("course_codes", []):
                facts.append((f"course:{c}", "referenced_by", [src], "code"))
                facts.append((f"course:{c}", "exists", None, "code"))    # unknown to the code agent
            for e in d.get("emails", []):
                facts.append((f"student:{e}", "referenced_by", [src], "code"))
                facts.append((f"student:{e}", "exists", None, "code"))
            cnt["references_found"] = int(d.get("reference_count", 0))
        stats = d.get("file_statistics") or (d if op == "file_statistics" else None)
        if stats and "lines" in stats:
            facts.append((f"file:{src}", "lines", stats["lines"], "code"))
    return facts, cnt
