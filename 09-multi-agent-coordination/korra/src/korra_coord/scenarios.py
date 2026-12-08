"""
Filename: scenarios.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17 (required scenarios and evidence)

The coordination scenario matrix. Every scenario runs real jobs (real PostgreSQL,
real C tool, real Project 14 agents) and checks its claims from the recorded trace,
the task table, the blackboard and the Project 16 hazard unit, never from timing luck:
faults and cancellations are triggered by named events (for example "cancel when
q04.s0 starts"), so each scenario happens the same way on every run.

    S1 design       M01 task graph built correctly      M02 dependency cycle refused
    S2 scheduling   M03 only ready tasks, bound N        M04 independent tasks overlap
                    M05 critical-path-first priority     M06 task state + ownership
                    M07 failure isolated                 M08 fail-fast cancels the rest
                    M09 transient failure retried        M10 timeout: revoke + late result refused
                    M11 job cancellation in flight
    S3 sync         M12 lost update race (unsafe) vs lock   M13 duplicate completion refused
                    M14 reducer: any order, same state      M15 shared service contention
                    M16 deadlock: naive vs ordered          M17 no stale read
                    M18 Project 16 hazard controls inside coordinated jobs
    S4 aggregate    M19 same digest for every N / backend / completion order
                    M20 partial failure + timeout reported explicitly, still deterministic
"""

from __future__ import annotations

import itertools
import json
import threading
import time
from pathlib import Path

from korra_coord.blackboard import Blackboard, TaskToken
from korra_coord.engine import Coordinator, CoordConfig, JobRun
from korra_coord.lg_backend import run_langgraph
from korra_coord.taskgraph import GraphError, plan_job
from korra_pipeline.resources import RESOURCE_ORDER, ResourceManager

JOBS_FILE = Path("tests/coord_jobs.json")
SIM = {"database": 30.0, "code": 30.0}          # SIMULATED agent think time for scenarios
SVC = {"database": 8.0, "code": 4.0}            # SIMULATED resource hold


def load_jobs(path: Path = JOBS_FILE) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def job(questions=None, job_id="J-STD", sim=None, extra_edges=None, **cfg) -> JobRun:
    jobs = load_jobs()
    g = plan_job(job_id, questions or jobs["standard"], jobs["caller"],
                 sim_ms=sim if sim is not None else SIM, extra_edges=extra_edges)
    c = CoordConfig(sim_ms=sim if sim is not None else SIM,
                    service_ms=cfg.pop("service_ms", SVC), **cfg)
    if c.backend == "langgraph":
        return run_langgraph(g, c)
    return Coordinator(g, c).run()


def inv_ok(run: JobRun) -> tuple[bool, str]:
    bad = {k: v[1] for k, v in run.invariants.items() if not v[0]}
    return not bad, f"{len(run.invariants)}/{len(run.invariants)} invariants" if not bad else f"broken: {bad}"


def chk(checks, name, ok, detail=""):
    checks.append((name, bool(ok), detail))


# ==================================================================== S1
def m01():
    jobs = load_jobs()
    g = plan_job("J-STD", jobs["standard"], jobs["caller"], sim_ms=SIM)
    s, c = g.summary(), []
    raw = [(t.input_from, t.task_id) for t in g.tasks.values() if t.input_from]
    chk(c, "graph is acyclic (Kahn order covers every task)", len(g.order) == len(g.tasks),
        f"{len(g.tasks)} tasks, order {g.order}")
    chk(c, "RAW edges come only from rule C1 (code -> database)",
        raw and all(g.tasks[a].agent == "code" and g.tasks[b].agent == "database" for a, b in raw),
        f"data edges {raw}")
    chk(c, "independent tasks identified", s["independent_pairs"] > 0 and s["roots"] > 1,
        f"{s['roots']} tasks ready at start, {s['independent_pairs']} independent pairs")
    chk(c, "levels computed", set(s["levels"]) == {0, 1}, f"levels {s['levels']}")
    chk(c, "critical path ends at a consumer", g.critical_path()[-1] in {b for _, b in raw},
        f"critical path {s['critical_path']}, est span {s['est_span_ms']} ms, "
        f"work/span bound {s['max_speedup_work_over_span']}x")
    amb = [q for q in g.questions if q.decision.route == "ambiguous"]
    chk(c, "ambiguous question issues no task", amb and not amb[0].task_ids,
        f"q{amb[0].index:02d} -> {amb[0].decision.rule}" if amb else "")
    chk(c, "shared resources declared per task", all(t.resources for t in g.tasks.values()
                                                     if t.agent == "database"),
        f"{g.resources_used()}")
    return c


def m02():
    jobs, c = load_jobs(), []
    try:
        plan_job("J-CYC", jobs["standard"], jobs["caller"], extra_edges=[("q02.s1", "q02.s0")])
        chk(c, "cycle refused before execution", False, "graph accepted a cycle")
    except GraphError as e:
        chk(c, "cycle refused before execution", e.code == "cycle_detected", e.message)
    try:
        plan_job("J-MIS", jobs["standard"], jobs["caller"], extra_edges=[("q99.s0", "q00.s0")])
        chk(c, "unknown dependency refused", False, "accepted")
    except GraphError as e:
        chk(c, "unknown dependency refused", e.code == "missing_dependency", e.message)
    return c


# ==================================================================== S2
def m03():
    r, c = job(max_workers=3), []
    p, q = r.table["q02.s0"], r.table["q02.s1"]
    chk(c, "consumer dispatched only after its producer committed",
        q.dispatched_ms >= p.committed_ms,
        f"q02.s0 committed {p.committed_ms:.1f} ms, q02.s1 dispatched {q.dispatched_ms:.1f} ms")
    chk(c, "concurrency bounded by N = 3", r.max_concurrency() <= 3,
        f"max running at once = {r.max_concurrency()}")
    chk(c, "bound reached (the scheduler fills free workers)", r.max_concurrency() == 3, "")
    chk(c, "all tasks succeeded", r.aggregate.status == "complete", r.aggregate.status)
    chk(c, "invariants", *inv_ok(r))
    return c


def m04():
    seq, par, c = job(max_workers=1), job(max_workers=4), []
    ints = sorted(par.intervals())
    overlaps = sum(1 for a, b in itertools.combinations(ints, 2) if a[0] < b[1] and b[0] < a[1])
    chk(c, "independent tasks overlap in time (N=4)", overlaps > 0,
        f"{overlaps} overlapping task pairs, {len({w for *_, w in ints})} workers used")
    chk(c, "concurrent makespan < 60 % of sequential",
        par.makespan_ms < 0.6 * seq.makespan_ms,
        f"sequential {seq.makespan_ms:.0f} ms, concurrent {par.makespan_ms:.0f} ms, "
        f"speedup {seq.makespan_ms / par.makespan_ms:.2f}x")
    chk(c, "N=1 never overlaps", seq.max_concurrency() == 1, "")
    return c


def m05():
    r, c = job(max_workers=1), []
    order = [e.task_id for e in r.events if e.kind == "running"]
    g = r.graph
    chk(c, "first dispatch = largest rank (critical path first)",
        order[0] == g.critical_path()[0],
        f"dispatch order {order}; ranks " +
        ", ".join(f"{t}={g.tasks[t].rank_ms:.0f}" for t in order[:3]))
    ok = True
    for i, t in enumerate(order):        # at every dispatch, no ready task had a larger key
        ready_then = [x for x in order[i:] if r.table[x].ready_ms is not None
                      and r.table[x].ready_ms <= r.table[t].dispatched_ms]
        best = min(ready_then, key=lambda x: (-g.tasks[x].rank_ms, x))
        ok &= best == t
    chk(c, "every dispatch picked the highest-priority ready task", ok, "")
    return c


def m06():
    r, c = job(max_workers=3), []
    from korra_coord.contracts import ALLOWED
    legal = all(b in ALLOWED[a] for rec in r.table.values()
                for a, b in zip(rec.history, rec.history[1:]))
    chk(c, "every task history follows the state machine", legal,
        "e.g. q02.s1: " + " -> ".join(r.table["q02.s1"].history))
    owners = {t: rec.owner for t, rec in r.table.items()}
    chk(c, "every executed task has exactly one owner worker", all(owners.values()),
        ", ".join(f"{t}:{w}" for t, w in sorted(owners.items())))
    workers = {w for *_, w in r.intervals()}
    chk(c, "owners are the N worker threads", workers <= {"W0", "W1", "W2"}, f"{sorted(workers)}")
    chk(c, "only the coordinator changed states (single writer)", not r.c.violations,
        f"{len(r.c.transitions)} transitions, 0 illegal")
    return c


def m07():
    faults = {"q02.s0": {"error": "tool_unavailable", "times": 99}}
    r, c = job(max_workers=3, faults=faults), []
    t = r.table
    chk(c, "producer failed", t["q02.s0"].state == "failed", t["q02.s0"].error_code)
    chk(c, "its dependent was skipped, never run",
        t["q02.s1"].state == "skipped" and t["q02.s1"].dispatched_ms is None, t["q02.s1"].note)
    others = [x for x in t if x not in ("q02.s0", "q02.s1")]
    chk(c, "every unrelated branch still succeeded",
        all(t[x].state == "succeeded" for x in others), f"{len(others)} other tasks succeeded")
    a = {x["question"]: x for x in r.aggregate.answers}
    chk(c, "aggregate is partial; q02 marked incomplete, others answered",
        r.aggregate.status == "partial" and a[2]["status"] == "incomplete"
        and a[0]["status"] == "answered", a[2]["answer"][:120])
    chk(c, "invariants", *inv_ok(r))
    return c


def m08():
    faults = {"q01.s0": {"error": "tool_unavailable", "times": 99, "think_ms": 0}}
    r, c = job(max_workers=2, faults=faults, failure_policy="fail_fast",
               sim={"database": 40.0, "code": 40.0}), []
    t = r.table
    cancel_t = next(e.t_ms for e in r.events if e.kind == "job_cancel")
    after = [x for x, rec in t.items() if rec.committed_ms and rec.committed_ms > cancel_t]
    chk(c, "first failure cancelled the job", r.aggregate.status == "cancelled", r.c.cancel_reason)
    chk(c, "tasks not yet started were cancelled",
        len(r.aggregate.cancelled) >= 1, f"cancelled {r.aggregate.cancelled}")
    chk(c, "nothing committed after the cancel", not after, f"{after or 'none'}")
    chk(c, "invariants", *inv_ok(r))
    return c


def m09():
    faults = {"q03.s0": {"error": "tool_failure", "times": 1}}
    r, c = job(max_workers=3, faults=faults), []
    rec = r.table["q03.s0"]
    chk(c, "transient failure retried and succeeded on attempt 2",
        rec.state == "succeeded" and rec.attempt == 2, " -> ".join(rec.history))
    chk(c, "retry recorded in the trace", any(e.kind == "retry" and e.task_id == "q03.s0"
                                              for e in r.events), "")
    chk(c, "invariants", *inv_ok(r))
    return c


def m10():
    faults = {"q02.s0": {"hold_ms": 700}}
    r, c = job(max_workers=3, faults=faults, task_timeout_s=0.25), []
    t = r.table
    chk(c, "hung task timed out", t["q02.s0"].state == "timed_out", t["q02.s0"].note)
    late = [e for e in r.events if e.kind == "late_discarded" and e.task_id == "q02.s0"]
    chk(c, "its late result was refused at the commit point",
        late and any(x[0] == "q02.s0" for x in r.env.bb.refused), late[0].detail if late else "")
    skip_t = next(e.t_ms for e in r.events if e.kind == "skipped" and e.task_id == "q02.s1")
    chk(c, "dependent skipped at the timeout, before the hung tool returned",
        skip_t < late[0].t_ms if late else False,
        f"skipped at {skip_t:.0f} ms, hung result arrived {late[0].t_ms:.0f} ms" if late else "")
    chk(c, "other tasks unaffected", sum(rec.state == "succeeded" for rec in t.values())
        == len(t) - 2, "")
    chk(c, "worker credit returned after the hung tool finished",
        r.invariants["credits_returned"][0], r.invariants["credits_returned"][1])
    chk(c, "invariants", *inv_ok(r))
    return c


def m11():
    r, c = job(max_workers=2, cancel_at="started:q04.s0",
               sim={"database": 40.0, "code": 40.0}), []
    t = r.table
    cancel_t = next(e.t_ms for e in r.events if e.kind == "job_cancel")
    after = [x for x, rec in t.items() if rec.committed_ms and rec.committed_ms > cancel_t]
    revoked = [x for x, rec in t.items() if rec.state == "cancelled" and rec.dispatched_ms]
    chk(c, "job cancelled in flight", r.aggregate.status == "cancelled", r.c.cancel_reason)
    chk(c, "running tasks revoked (cooperative stop)", revoked, f"revoked {revoked}")
    chk(c, "queued tasks never started",
        all(t[x].dispatched_ms is None for x in r.aggregate.cancelled if x not in revoked), "")
    chk(c, "nothing committed after the cancel", not after, f"{after or 'none'}")
    chk(c, "resources and credits released", r.invariants["resources_released_capacity_kept"][0]
        and r.invariants["credits_returned"][0], "")
    chk(c, "invariants", *inv_ok(r))
    return c


# ==================================================================== S3
def _hammer(bb: Blackboard, safe: bool, threads=8, each=25) -> int:
    gate = threading.Barrier(threads)

    def run():
        gate.wait()
        for _ in range(each):
            (bb.safe_add if safe else bb.unsafe_add)("records_read", 1)
    ths = [threading.Thread(target=run) for _ in range(threads)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    return bb.counters["records_read"]


def m12():
    c = []
    unsafe = _hammer(Blackboard(rmw_gap_s=0.0005), safe=False)
    safe = _hammer(Blackboard(rmw_gap_s=0.0005), safe=True)
    chk(c, "UNSAFE read-modify-write loses updates", unsafe < 200,
        f"8 threads x 25 increments: counter = {unsafe} (expected 200, lost {200 - unsafe})")
    chk(c, "critical section (mutex): no update lost", safe == 200, f"counter = {safe}")
    z = {"database": 0.0, "code": 0.0}
    r = job(max_workers=8, safe_state=False, sim=z, service_ms=z)
    s = job(max_workers=8, safe_state=True, sim=z, service_ms=z)
    lost = r.env.bb.lost_updates()
    chk(c, "real job (8 workers): locked counters never lose an update",
        not s.env.bb.lost_updates(),
        f"without the lock: lost {lost or 'none this run'}"
        + (f", so the digest changed ({r.aggregate.digest[:8]} vs {s.aggregate.digest[:8]})"
           if lost else "") + "; with the lock: lost none")
    return c


def m13():
    c = []
    r = job(max_workers=3, faults={"q00.s0": {"duplicate": True}})
    dup = [e for e in r.events if e.kind == "duplicate_rejected"]
    chk(c, "duplicate result message rejected", dup, dup[0].detail if dup else "")
    chk(c, "task committed exactly once", r.c.commit_count["q00.s0"] == 1 and
        sum(1 for t, *_ in r.env.bb.commits if t == "q00.s0") == 1, "")
    bb, tok = Blackboard(), TaskToken("qX", 1)
    first = bb.try_commit(tok, [], {"tasks_committed": 1})[0]
    second = bb.try_commit(tok, [], {"tasks_committed": 1})[0]
    chk(c, "commit point is write-once per attempt", first and not second,
        f"first {first}, second {second}: {bb.refused[-1][2] if bb.refused else ''}")
    tok2 = TaskToken("qY", 1)
    rv = bb.revoke(tok2, "timeout")
    late = bb.try_commit(tok2, [], {"tasks_committed": 1})[0]
    chk(c, "after revoke (timeout) a commit is impossible", rv and not late, "")
    chk(c, "invariants", *inv_ok(r))
    return c


def m14():
    c = []
    updates = [("course:EE330", "exists", None, "code", "q02.s0"),
               ("course:EE330", "exists", False, "verified", "q02.s1"),
               ("course:EE330", "name", "Electronics (code comment)", "code", "q01.s0"),
               ("course:EE330", "name", "Unknown", "code", "q00.s0")]
    finals = set()
    for perm in itertools.permutations(updates):
        bb = Blackboard()
        for key, f, v, src, tid in perm:
            bb.try_commit(TaskToken(tid, 1), [(key, f, v, src)], {})
        finals.add(json.dumps(bb.snapshot(), sort_keys=True))
    chk(c, "reducer gives one final state for all 24 commit orders", len(finals) == 1,
        f"{len(finals)} distinct final state(s): {next(iter(finals))[:140]}")
    digests = {job(max_workers=4, jitter_ms=40.0, seed=s).aggregate.shared_state.__repr__()
               for s in (1, 2, 3)}
    chk(c, "real jobs with shuffled completion order: same shared state", len(digests) == 1,
        "3 seeds, jitter 0-40 ms per task")
    r = job(max_workers=4)
    chk(c, "conflicts resolved by rule (database beats code)",
        r.aggregate.shared_state["facts"]["course:EE330"]["exists"] is False,
        f"{len(r.env.bb.conflicts)} conflicting field updates, e.g. "
        f"{r.env.bb.conflicts[0] if r.env.bb.conflicts else 'none'}")
    return c


def m15():
    r, c = job(max_workers=4, service_ms={"database": 20.0, "code": 4.0}), []
    s = r.env.res.summary()["student_db"]
    chk(c, "student_db never used by two tasks at once", s["max_in_use"] == 1,
        f"{s['uses']} uses, {s['conflicts']} conflicts, {s['total_wait_ms']} ms waited")
    chk(c, "contention happened and was recorded", s["conflicts"] > 0, "")
    busy = [e for e in r.env.hu.events if e.kind == "resource_busy"]
    grants = {g[1]: g[3] for g in r.env.res.grant_log}
    early = [e.hazard_id for e in busy if grants.get(e.work_item, 1e9) < e.detected_ms]
    chk(c, "every conflict detected BEFORE the grant, resolved by stall (Project 16 arbiter)",
        busy and not early and all(e.resolution == "stall" for e in busy),
        f"{len(busy)} resource_busy hazards")
    chk(c, "invariants", *inv_ok(r))
    return c


def m16():
    c = []
    a, b = threading.Lock(), threading.Lock()
    gate = threading.Barrier(2)
    waiting, got = {}, {}

    def naive(first, second, name):
        with first:
            gate.wait()                                  # both hold their first lock
            waiting[name] = True
            got[name] = second.acquire(timeout=0.6)      # recovery: give up (back off)
            waiting[name] = False
            if got[name]:
                second.release()
    t1 = threading.Thread(target=naive, args=(a, b, "T1"))
    t2 = threading.Thread(target=naive, args=(b, a, "T2"))
    t1.start(); t2.start()
    time.sleep(0.25)                                     # watchdog
    stuck = waiting.get("T1") and waiting.get("T2")
    t1.join(); t2.join()
    chk(c, "naive opposite lock order -> circular wait (deadlock)", stuck,
        "after 250 ms: T1 holds A and waits for B, T2 holds B and waits for A")
    chk(c, "naive version only recovers by timing out", not (got["T1"] and got["T2"]),
        f"T1 got its 2nd lock: {got['T1']}, T2: {got['T2']} (at least one had to give up)")
    res = ResourceManager(timeout_s=2.0)
    gate2 = threading.Barrier(2)
    done = {}

    def ordered(rs, name):
        gate2.wait()
        with res.claim(rs, "J-DL", name):
            time.sleep(0.05)
        done[name] = True
    t1 = threading.Thread(target=ordered, args=(["routing_log", "student_db"], "T1"))
    t2 = threading.Thread(target=ordered, args=(["student_db", "routing_log"], "T2"))
    t1.start(); t2.start(); t1.join(3); t2.join(3)
    chk(c, "Korra: same two resources requested in opposite order -> both finish",
        done.get("T1") and done.get("T2"),
        f"claims sorted to the global order {' -> '.join(RESOURCE_ORDER)}")
    r = job(max_workers=4, service_ms={"database": 15.0, "code": 4.0})
    order_ok = [t for t, rec in r.table.items()
                if rec.claimed_ms is not None and not (rec.released_ms <= rec.finished_ms)]
    chk(c, "lock hierarchy: every task released its resources BEFORE taking the blackboard lock",
        not order_ok and r.invariants["every_task_terminal_once"][0],
        f"{sum(rec.claimed_ms is not None for rec in r.table.values())} tasks checked "
        f"(release time <= commit time); blackboard lock wait {r.env.bb.lock_wait_ms:.2f} ms total")
    return c


def m17():
    r, c = job(max_workers=4), []
    p, q = r.table["q02.s0"], r.table["q02.s1"]
    sent = {e.task_id: e.detail for e in r.events if e.kind == "forward"}
    chk(c, "consumer read the producer's COMMITTED value",
        q.dispatched_ms >= p.committed_ms and "q02.s0" in sent.get("q02.s1", ""),
        sent.get("q02.s1", ""))
    codes = sorted(x["course_code"] for x in q.result.data["courses"])
    chk(c, "operands equal the producer result", codes == p.result.data["course_codes"],
        f"verified {codes}")
    vers = [v for *_, v in r.env.bb.commits]
    chk(c, "blackboard versions strictly increase (one commit at a time)",
        vers == sorted(vers) and len(set(vers)) == len(vers), f"v1..v{max(vers)}")
    return c


def m18():
    r, c = job(max_workers=4, service_ms={"database": 15.0, "code": 4.0},
               faults={"q01.s0": {"hold_ms": 600}}, task_timeout_s=0.25), []
    kinds = {}
    for e in r.env.hu.events:
        kinds.setdefault((e.hazard_class, e.kind), set()).add(e.resolution)
    chk(c, "structural: resource_busy -> stall", ("structural", "resource_busy") in kinds,
        f"{kinds.get(('structural', 'resource_busy'))}")
    chk(c, "data: raw_pending_producer -> forward", ("data", "raw_pending_producer") in kinds,
        f"{kinds.get(('data', 'raw_pending_producer'))}")
    chk(c, "control: task_timeout + stale_result -> timeout_release / discard",
        ("control", "task_timeout") in kinds and ("control", "stale_result") in kinds, "")
    chk(c, "every hazard resolved", r.invariants["every_hazard_resolved"][0],
        f"{len(r.env.hu.events)} hazard events")
    return c


# ==================================================================== S4
def m19():
    c, digests, orders = [], {}, set()
    runs = [("inline N=1", dict(backend="inline", max_workers=1))]
    runs += [(f"dataflow N={n}", dict(max_workers=n)) for n in (1, 2, 4, 8)]
    runs += [(f"N=4 jitter seed {s}", dict(max_workers=4, jitter_ms=40.0, seed=s)) for s in (1, 2, 3)]
    runs += [("langgraph N=4", dict(backend="langgraph", max_workers=4))]
    for name, cfg in runs:
        r = job(**cfg)
        digests[name] = r.aggregate.digest
        orders.add(tuple(e.task_id for e in r.events if e.kind == "succeeded"))
    chk(c, "completion order really changed between runs", len(orders) > 1,
        f"{len(orders)} different completion orders")
    chk(c, "one digest for every run", len(set(digests.values())) == 1,
        "; ".join(f"{k}: {v[:10]}" for k, v in digests.items()))
    return c


def m20():
    qs = load_jobs()["standard"] + ["Analyze broken.py"]     # q12: real syntax error
    f = {"q02.s0": {"hold_ms": 700}}                          # q02.s0: hung, times out
    r1 = job(qs, "J-PART", max_workers=4, faults=f, task_timeout_s=0.3)
    r2 = job(qs, "J-PART", max_workers=2, faults=f, task_timeout_s=0.3, jitter_ms=30.0, seed=7)
    a, c = r1.aggregate, []
    ans = {x["question"]: x for x in a.answers}
    chk(c, "partial result reported, not hidden", a.status == "partial",
        f"failed {a.failed}, timed_out {a.timed_out}, skipped {a.skipped}")
    chk(c, "failed task explained in its answer",
        ans[12]["status"] == "incomplete" and "failed" in ans[12]["answer"], ans[12]["answer"][:110])
    chk(c, "timed-out task and its skipped dependent explained in the answer",
        ans[2]["status"] == "incomplete" and "timed_out" in ans[2]["answer"]
        and "skipped" in ans[2]["answer"], ans[2]["answer"][:110])
    chk(c, "every other question answered",
        sum(x["status"] == "answered" for x in a.answers) == len(a.answers) - 3, "")
    chk(c, "same digest with N=4 and N=2 + shuffled order", a.digest == r2.aggregate.digest,
        f"{a.digest[:12]} / {r2.aggregate.digest[:12]}")
    return c


SCENARIOS = {
    "M01": ("S1", "task graph decomposition", m01),
    "M02": ("S1", "dependency cycle refused", m02),
    "M03": ("S2", "only ready tasks; bounded concurrency", m03),
    "M04": ("S2", "independent tasks run in parallel", m04),
    "M05": ("S2", "critical-path-first priority", m05),
    "M06": ("S2", "task state and ownership", m06),
    "M07": ("S2", "failure isolation (policy isolate)", m07),
    "M08": ("S2", "failure propagation (policy fail_fast)", m08),
    "M09": ("S2", "transient failure retried", m09),
    "M10": ("S2", "timeout: revoke, skip dependents, refuse late result", m10),
    "M11": ("S2", "job cancellation in flight", m11),
    "M12": ("S3", "race: lost update without the lock", m12),
    "M13": ("S3", "duplicate completion refused", m13),
    "M14": ("S3", "conflicting updates: deterministic reducer", m14),
    "M15": ("S3", "shared service contention (student_db)", m15),
    "M16": ("S3", "deadlock: naive lock order vs global order", m16),
    "M17": ("S3", "no stale read of a producer", m17),
    "M18": ("S3", "Project 16 hazard controls preserved", m18),
    "M19": ("S4", "deterministic aggregate (N, backend, order)", m19),
    "M20": ("S4", "partial failure + timeout in the aggregate", m20),
}


def run_matrix(only: list[str] | None = None, repeat: int = 1, verbose: bool = False,
               printer=print) -> dict:
    ids = [i for i in SCENARIOS if not only or i in only]
    results = {}
    for i in ids:
        sec, title, fn = SCENARIOS[i]
        runs = []
        for k in range(repeat):
            t0 = time.perf_counter()
            try:
                checks = fn()
            except Exception as exc:                         # a crash is a failed scenario
                checks = [("scenario ran", False, f"{type(exc).__name__}: {exc}")]
            runs.append({"checks": checks, "ms": round((time.perf_counter() - t0) * 1000)})
        ok = all(all(x[1] for x in run["checks"]) for run in runs)
        results[i] = {"section": sec, "title": title, "passed": ok, "runs": runs}
        printer(f"{i} [{sec}] {'PASS' if ok else 'FAIL'}  {title}  "
                f"({repeat} run(s), {sum(r['ms'] for r in runs)} ms)")
        if verbose or not ok:
            for name, good, detail in runs[-1]["checks"]:
                printer(f"      {'ok ' if good else 'BAD'}  {name}" + (f": {detail}" if detail else ""))
    return results
