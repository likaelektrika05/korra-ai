"""
Filename: hazard_tests.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 16 (Korra: Hazard Detection and Resolution)

SECTION 4: the integrated hazard demonstration and evaluation.

    korra-pipe hazards [--repeat 3] [--only H06,H15] [--verbose]
        Runs the deterministic hazard matrix (tests/hazard_cases.json style, defined
        below in SCENARIOS). For every scenario it checks:
          detected     the expected hazard events exist (class, kind, resolution)
          before       each hazard was detected BEFORE the unsafe access/completion
                       (compared with the hazard-unit signal times)
          never        unsafe things that must not happen did not happen
                       (e.g. a stale result was never committed)
          correct      the final answer equals the REFERENCE answer: the same final
                       request text run alone, sequential, single-issue, no faults
          recovered    the recovery invariants hold (hazards.check_invariants)
          determinism  --repeat N runs give the same hazard signature every time
        Writes evidence/hazard_report.md, evidence/hazard_results.json and
        diagrams/p16/hazard_timing_*.png.

    korra-pipe hazard-eval [--repeat 3]
        Measures the cost of hazard management: stalls, flushes, retries and the
        throughput/latency effect of each policy. Writes evidence/hazard_eval.md,
        evidence/hazard_eval.json and diagrams/p16/hazard_eval.png.

Request ids are fixed (Q-H01A, ...), so signals such as "granted:Q-H01A/S4/w0:student_db"
name exact work items and the scenarios replay identically.
"""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

from korra_pipeline.pipeline import Pipeline, PipelineConfig
from korra_pipeline.timing import hazard_png, hazard_text, text_diagram
from korra_react import guards

I = {"user_role": "instructor", "user_name": "Prof Nunez"}
LINE = "-" * 78

ROSTER_475 = "Who is enrolled in COMPE475?"
ROSTER_101 = "Who is enrolled in CS101?"
DEPENDENT = ("Check whether the courses and emails in samples/enrollment_check.py "
             "exist in the database")
DEP_MISSING = "Check whether the courses and emails in samples/no_such_file.py exist in the database"
INDEPENDENT = "Show the roster for CS101 and count the lines in samples/notes.txt"
ANALYZE = "Analyze samples/grade_calc.py"
STATS = "How many lines and words are in samples/clamp.c?"


def R(rid, text, faults=None, actions=None, ctx=None):
    d = {"request_id": rid, "context": ctx or I, "text": text}
    if faults:
        d["faults"] = faults
    if actions:
        d["actions"] = actions
    return d


def gate(sig, step="w0", **kw):
    return {"items": {step: {"gate": sig, **kw}}}


# ======================================================================= scenarios
SCENARIOS = [
    # ------------------------------------------------------------ structural
    {"id": "H01", "cls": "structural", "title": "student_db busy: second request stalls until the holder releases",
     "requests": [R("Q-H01A", ROSTER_475, gate("detected:structural:Q-H01B")),
                  R("Q-H01B", ROSTER_101, {"items": {"w0": {"pre_ms": 30}}})],
     "expect": {"hazards": [("Q-H01B", "structural", "resource_busy", "stall")],
                "before": [("Q-H01B", "resource_busy", "granted:Q-H01B/S4/w0:student_db"),
                           ("Q-H01B", "resource_busy", "released:Q-H01A/S4/w0:student_db")],
                "ref": {"Q-H01A": ROSTER_475, "Q-H01B": ROSTER_101}}},
    {"id": "H02", "cls": "structural", "title": "oldest request first: grants follow admission order, not asking order",
     "config": {"process_workers": 4},
     "requests": [R("Q-H02A", "List all courses", gate("detected:structural:Q-H02B")),
                  R("Q-H02B", ROSTER_475, {"items": {"w0": {"pre_ms": 120}}}),
                  R("Q-H02C", ROSTER_101, {"items": {"w0": {"pre_ms": 20}}}),
                  R("Q-H02D", "Who is enrolled in MATH150?", {"items": {"w0": {"pre_ms": 40}}})],
     "expect": {"hazards": [("Q-H02B", "structural", "resource_busy", "stall"),
                            ("Q-H02C", "structural", "resource_busy", "stall"),
                            ("Q-H02D", "structural", "resource_busy", "stall")],
                "asked_order": ("student_db", ["Q-H02C", "Q-H02D", "Q-H02B"]),
                "grant_order": ("student_db", ["Q-H02A", "Q-H02B", "Q-H02C", "Q-H02D"]),
                "ref": {"Q-H02A": "List all courses", "Q-H02B": ROSTER_475,
                        "Q-H02C": ROSTER_101, "Q-H02D": "Who is enrolled in MATH150?"}}},
    {"id": "H03", "cls": "structural", "title": "C tool busy (capacity 1); samples_store has room (capacity 2): no hazard there",
     "requests": [R("Q-H03A", STATS, gate("detected:structural:Q-H03B")), R("Q-H03B", ANALYZE, {"items": {"w0": {"pre_ms": 30}}})],
     "expect": {"hazards": [("Q-H03B", "structural", "resource_busy", "stall")],
                "resource_of": ("Q-H03B", "resource_busy", "file_stats_tool"),
                "no_hazard_on": "samples_store",
                "before": [("Q-H03B", "resource_busy", "granted:Q-H03B/S4/w0:file_stats_tool")],
                "ref": {"Q-H03A": STATS, "Q-H03B": ANALYZE}}},
    {"id": "H04", "cls": "structural", "title": "schedule around the stall: the code item of a combined request runs while its DB item waits",
     "requests": [R("Q-H04A", ROSTER_475, gate(["detected:structural:Q-H04B",
                                                "committed:Q-H04B/S4/w1"])),
                  R("Q-H04B", INDEPENDENT, {"items": {"w0": {"pre_ms": 10}}})],
     "expect": {"hazards": [("Q-H04B", "structural", "resource_busy", "stall")],
                "order": [("committed:Q-H04B/S4/w1", "granted:Q-H04B/S4/w0:student_db")],
                "ref": {"Q-H04A": ROSTER_475, "Q-H04B": INDEPENDENT}}},
    {"id": "H05", "cls": "structural", "title": "holder never lets go: the waiter gives up (timeout) and every resource is released",
     "config": {"resource_timeout_s": 0.3},
     "requests": [R("Q-H05A", ROSTER_475, gate("resolved:structural:Q-H05B")),
                  R("Q-H05B", ROSTER_101, {"items": {"w0": {"pre_ms": 30}}})],
     "expect": {"hazards": [("Q-H05B", "structural", "resource_busy", "timeout_release")],
                "status": {"Q-H05B": "incomplete"},
                "never": ["granted:Q-H05B/S4/w0:student_db"],
                "ref": {"Q-H05A": ROSTER_475}}},
    # ------------------------------------------------------------ data
    {"id": "H06", "cls": "data", "title": "RAW inside a request: w1 stalls on w0, then w0's value is FORWARDED",
     "config": {"stage_ms": {"process": 40}},
     "requests": [R("Q-H06", DEPENDENT)],
     "expect": {"hazards": [("Q-H06", "data", "raw_pending_producer", "stall_then_forward")],
                "before": [("Q-H06", "raw_pending_producer", "granted:Q-H06/S4/w1:student_db"),
                           ("Q-H06", "raw_pending_producer", "published:Q-H06/S4/w0")],
                "ref": {"Q-H06": DEPENDENT}}},
    {"id": "H07", "cls": "data", "title": "forwarding OFF: the consumer must wait until the producer's result is committed",
     "config": {"stage_ms": {"process": 40}, "writeback_ms": 60, "forwarding": False},
     "requests": [R("Q-H07", DEPENDENT)],
     "expect": {"hazards": [("Q-H07", "data", "raw_pending_producer", "stall_until_commit")],
                "order": [("committed:Q-H07/S4/w0", "granted:Q-H07/S4/w1:student_db")],
                "ref": {"Q-H07": DEPENDENT}}},
    {"id": "H08", "cls": "data", "title": "forwarding ON, same write-back delay: the consumer starts before the commit",
     "config": {"stage_ms": {"process": 40}, "writeback_ms": 60, "forwarding": True},
     "requests": [R("Q-H08", DEPENDENT)],
     "expect": {"hazards": [("Q-H08", "data", "raw_pending_producer", "stall_then_forward")],
                "order": [("granted:Q-H08/S4/w1:student_db", "committed:Q-H08/S4/w0")],
                "ref": {"Q-H08": DEPENDENT}}},
    {"id": "H09", "cls": "data", "title": "producer fails (file not found): consumer squashed, database never touched",
     "requests": [R("Q-H09", DEP_MISSING, {"items": {"w0": {"hold_ms": 30}}})],
     "expect": {"hazards": [("Q-H09", "data", "raw_pending_producer", "stall"),
                            ("Q-H09", "data", "producer_failed", "squash_consumer")],
                "never": ["granted:Q-H09/S4/w1:student_db"],
                "ref": {"Q-H09": DEP_MISSING}}},
    {"id": "H10", "cls": "data", "title": "producer times out: waiting consumer released at once (no hang), request incomplete",
     "config": {"item_timeout_s": 0.3},
     "requests": [R("Q-H10", DEPENDENT, {"items": {"w0": {"hold_ms": 900}}})],
     "expect": {"hazards": [("Q-H10", "data", "raw_pending_producer", "stall"),
                            ("Q-H10", "data", "producer_failed", "squash_consumer")],
                "status": {"Q-H10": "incomplete"}, "max_latency_ms": {"Q-H10": 1500},
                "never": ["granted:Q-H10/S4/w1:student_db"]}},
    # ------------------------------------------------------------ control
    {"id": "H11", "cls": "control", "title": "route unresolved (ambiguous): nothing is issued on a guess",
     "requests": [R("Q-H11", "What is the GPA?")],
     "expect": {"hazards": [("Q-H11", "control", "route_unresolved", "no_dispatch")],
                "no_items": ["Q-H11"], "ref": {"Q-H11": "What is the GPA?"}}},
    {"id": "H12", "cls": "control", "title": "decision fails once (transient): retried, then the normal path",
     "requests": [R("Q-H12", ROSTER_475, {"classify": {"fail_times": 1}})],
     "expect": {"hazards": [("Q-H12", "control", "decision_failed", "retry")],
                "ref": {"Q-H12": ROSTER_475}}},
    {"id": "H13", "cls": "control", "title": "decision keeps failing: retry budget used up, controlled error, nothing dispatched",
     "requests": [R("Q-H13", ROSTER_475, {"classify": {"fail_times": 3}})],
     "expect": {"hazards": [("Q-H13", "control", "decision_failed", "retry_exhausted")],
                "status": {"Q-H13": "error"}, "reason": {"Q-H13": "decision_failed"},
                "no_items": ["Q-H13"]}},
    {"id": "H14", "cls": "control", "title": "amended while S2 works on the old text: rerouted at S3 entry, no work to flush",
     "config": {"stage_ms": {"classify": 80}},
     "requests": [R("Q-H14", ROSTER_475, actions=[
         {"when": "working:classify:{rid}", "do": "amend", "text": ANALYZE}])],
     "expect": {"hazards": [("Q-H14", "control", "route_changed", "reroute")],
                "hazard_stage": ("Q-H14", "route_changed", "dispatch"),
                "no_items_epoch0": ["Q-H14"], "epoch": {"Q-H14": 1},
                "ref": {"Q-H14": ANALYZE}}},
    {"id": "H15", "cls": "control", "title": "amended while its DB item runs: stale result discarded, path flushed, rerouted",
     "requests": [R("Q-H15", ROSTER_475, gate("amended:Q-H15"), actions=[
         {"when": "granted:{rid}/S4/w0:student_db", "do": "amend", "text": ROSTER_101}])],
     "expect": {"hazards": [("Q-H15", "control", "stale_result", "discard"),
                            ("Q-H15", "control", "route_changed", "flush_reroute")],
                "before": [("Q-H15", "route_changed", "committing:Q-H15")],
                "never": ["committed:Q-H15/S4/w0"], "not_in_answer": {"Q-H15": ["COMPE475"]},
                "epoch": {"Q-H15": 1}, "ref": {"Q-H15": ROSTER_101}}},
    {"id": "H16", "cls": "control", "title": "control beats structural: amended while waiting for student_db, wait abandoned",
     "requests": [R("Q-H16A", "List all courses", gate("committed:Q-H16B/S4/e1.w0")),
                  R("Q-H16B", ROSTER_475, {"items": {"w0": {"pre_ms": 10}}}, actions=[
                      {"when": "detected:structural:{rid}", "do": "amend", "text": ANALYZE}])],
     "expect": {"hazards": [("Q-H16B", "structural", "resource_busy", "stall"),
                            ("Q-H16B", "control", "route_changed", "flush_reroute")],
                "never": ["granted:Q-H16B/S4/w0:student_db"],
                "order": [("committing:Q-H16B", "released:Q-H16A/S4/w0:student_db")],
                "epoch": {"Q-H16B": 1},
                "ref": {"Q-H16A": "List all courses", "Q-H16B": ANALYZE}}},
    {"id": "H17", "cls": "control", "title": "cancelled while its item runs: flushed, no result kept, one 'cancelled' response",
     "requests": [R("Q-H17", ROSTER_475, gate("cancelled:Q-H17"), actions=[
         {"when": "granted:{rid}/S4/w0:student_db", "do": "cancel"}])],
     "expect": {"hazards": [("Q-H17", "control", "request_cancelled", "flush_cancel")],
                "status": {"Q-H17": "cancelled"}, "never": ["committed:Q-H17/S4/w0"],
                "no_results": ["Q-H17"]}},
    {"id": "H18", "cls": "control", "title": "control beats data: cancelled while the consumer waits on its producer",
     "requests": [R("Q-H18", DEPENDENT, {"items": {"w0": {"hold_ms": 300}}}, actions=[
         {"when": "detected:raw_pending_producer:{rid}", "do": "cancel"}])],
     "expect": {"hazards": [("Q-H18", "data", "raw_pending_producer", "stall"),
                            ("Q-H18", "control", "request_cancelled", "flush_cancel")],
                "status": {"Q-H18": "cancelled"},
                "never": ["granted:Q-H18/S4/w1:student_db", "committed:Q-H18/S4/w0"]}},
    {"id": "H19", "cls": "control", "title": "a stale result reaches S5 (injected late writer): the S5 guard drops it",
     "requests": [R("Q-H19", ROSTER_475, {**gate("amended:Q-H19"), "process": {"inject_stale": True}},
                    actions=[{"when": "granted:{rid}/S4/w0:student_db", "do": "amend",
                              "text": ROSTER_101}])],
     "expect": {"hazards": [("Q-H19", "control", "route_changed", "flush_reroute")],
                "hazard_stage": ("Q-H19", "stale_result", "synthesize"),
                "not_in_answer": {"Q-H19": ["COMPE475", "old path"]},
                "epoch": {"Q-H19": 1}, "ref": {"Q-H19": ROSTER_101}}},
    {"id": "H20", "cls": "control", "title": "amended at S5 entry (before the commit point): S5 replays S2-S4 for the new path",
     "requests": [R("Q-H20", ROSTER_475, {"synthesize": {"delay_ms": 150}}, actions=[
         {"when": "working:synthesize:{rid}", "do": "amend", "text": STATS}])],
     "expect": {"hazards": [("Q-H20", "control", "route_changed", "flush_reroute")],
                "hazard_stage": ("Q-H20", "route_changed", "synthesize"),
                "before": [("Q-H20", "route_changed", "committing:Q-H20")],
                "epoch": {"Q-H20": 1}, "ref": {"Q-H20": STATS}}},
    {"id": "H21", "cls": "control", "title": "amend after the commit point: refused (too late), original answer stands",
     "requests": [R("Q-H21", ROSTER_475, actions=[
         {"when": "committing:{rid}", "do": "amend", "text": ROSTER_101}])],
     "expect": {"no_hazard_request": ["Q-H21"], "action_refused": ["Q-H21"],
                "epoch": {"Q-H21": 0}, "ref": {"Q-H21": ROSTER_475}}},
]


def integrated_requests() -> list[dict]:
    """H22: one overlapped batch that triggers every hazard class at once, mixed into
    the Project 15 10-request workload."""
    wl = json.loads(Path("tests/workload.json").read_text(encoding="utf-8"))
    reqs = [R(f"Q-H22-{i:02d}", c["request"], ctx=c.get("context")) for i, c in enumerate(wl)]
    reqs += [R("Q-H22-D", DEPENDENT),
             R("Q-H22-M", ROSTER_475, gate("amended:Q-H22-M"), actions=[
                 {"when": "granted:{rid}/S4/w0:student_db", "do": "amend", "text": ANALYZE}]),
             R("Q-H22-X", ROSTER_101, gate("cancelled:Q-H22-X"), actions=[
                 {"when": "granted:{rid}/S4/w0:student_db", "do": "cancel"}]),
             R("Q-H22-A", "What is the GPA?"),
             R("Q-H22-R", "List all courses", {"classify": {"fail_times": 1}})]
    return reqs


SCENARIOS.append({
    "id": "H22", "cls": "integrated", "loose": True,
    "title": "integrated: 15 overlapped requests, every hazard class at once, all answers correct",
    "config": {"stage_ms": {s: 20 for s in ("intake", "classify", "dispatch", "process",
                                            "synthesize")}},
    "requests": None,      # built at run time (integrated_requests)
    "expect": {"classes": ["structural", "data", "control"],
               "hazards": [("Q-H22-D", "data", "raw_pending_producer", "stall_then_forward"),
                           ("Q-H22-M", "control", "route_changed", "flush_reroute"),
                           ("Q-H22-X", "control", "request_cancelled", "flush_cancel"),
                           ("Q-H22-A", "control", "route_unresolved", "no_dispatch"),
                           ("Q-H22-R", "control", "decision_failed", "retry")],
               "status": {"Q-H22-X": "cancelled"},
               "ref_all": True}})


# ======================================================================= reference answers
_REF: dict = {}


def reference(text: str, ctx: dict) -> tuple:
    """The CORRECT result: the final request text alone, sequential, single-issue,
    no faults, no other request in flight."""
    key = (text, json.dumps(ctx, sort_keys=True))
    if key not in _REF:
        b = Pipeline(PipelineConfig(log_routes=False, multi_issue=False)).run_sequential(
            [{"context": ctx, "text": text}])
        r = b.responses[0]
        _REF[key] = (r.route, r.status, r.answer)
    return _REF[key]


# ======================================================================= run + check
def run_scenario(sc: dict):
    cfg = PipelineConfig(log_routes=False, **sc.get("config", {}))
    reqs = sc["requests"] if sc["requests"] is not None else integrated_requests()
    b = Pipeline(cfg).run(reqs, sc.get("mode", "overlapped"))
    return b, reqs


def signature(sc, b) -> list:
    sig = []
    for r in b.responses:
        hz = sorted((h.hazard_class, h.kind, h.resolution, h.stage,
                     (h.work_item or "").replace(r.request_id, "")) for h in r.pipeline.hazards)
        if sc.get("loose"):           # integrated batch: natural conflicts vary in number
            hz = sorted({(h[0], h[1], h[2]) for h in hz if h[0] != "structural"})
        sig.append((r.request_id, r.status, r.pipeline.path_epoch, tuple(hz)))
    return sig


def _ev(b, rid, kind):
    return [h for r in b.responses if r.request_id == rid for h in r.pipeline.hazards
            if h.kind == kind]


def check(sc: dict, b, reqs) -> list[tuple[str, bool, str]]:
    exp, hu = sc["expect"], b.hu
    byid = {r.request_id: r for r in b.responses}
    sig = hu.signal_ms
    rows = []

    def add(name, ok, detail):
        rows.append((name, bool(ok), detail))

    for rid, cls, kind, resol in exp.get("hazards", []):
        evs = [h for h in byid[rid].pipeline.hazards if h.hazard_class == cls and h.kind == kind]
        ok = any(h.resolution == resol for h in evs)
        add("detected", ok, f"{rid}: {cls}/{kind} -> "
            f"{', '.join(f'{h.hazard_id} {h.resolution} ({h.cost_ms:.0f} ms)' for h in evs) or 'NOT DETECTED'}"
            f" (expected {resol})")
    for rid, kind, signal in exp.get("before", []):
        evs = _ev(b, rid, kind)
        t = sig.get(signal)
        ok = bool(evs) and t is not None and evs[0].detected_ms <= t
        add("before", ok, f"{rid}: {kind} detected at "
            f"{evs[0].detected_ms if evs else float('nan'):.1f} ms <= '{signal}' at "
            f"{t if t is not None else float('nan'):.1f} ms")
    for a, z in exp.get("order", []):
        ta, tz = sig.get(a), sig.get(z)
        add("order", ta is not None and tz is not None and ta <= tz,
            f"'{a}' at {ta} ms before '{z}' at {tz} ms")
    for s in exp.get("never", []):
        add("never", s not in sig, f"'{s}' {'never happened' if s not in sig else 'HAPPENED at ' + str(sig[s])}")
    if "resource_of" in exp:
        rid, kind, resource = exp["resource_of"]
        evs = _ev(b, rid, kind)
        add("resource", evs and evs[0].resource == resource,
            f"{rid}: conflict on {evs[0].resource if evs else None}")
    if "no_hazard_on" in exp:
        n = [h for h in hu.events if h.resource == exp["no_hazard_on"]]
        add("no_hazard", not n, f"hazards on {exp['no_hazard_on']}: {len(n)} "
            f"(used {b.res.uses[exp['no_hazard_on']]}x, max {b.res.max_in_use[exp['no_hazard_on']]} at once)")
    if "asked_order" in exp:
        res_, want = exp["asked_order"]
        asked = [h.request_id for h in sorted(hu.events, key=lambda h: h.detected_ms)
                 if h.kind == "resource_busy" and h.resource == res_]
        add("asked_order", asked == want, f"{res_} requested (while busy) in order {asked}")
    if "grant_order" in exp:
        res_, want = exp["grant_order"]
        got = [g[1].split("/")[0] for g in b.res.grant_log if g[0] == res_]
        add("grant_order", got == want, f"{res_} granted in order {got} (oldest first)")
    if "hazard_stage" in exp:
        rid, kind, stage = exp["hazard_stage"]
        evs = _ev(b, rid, kind)
        add("stage", any(h.stage == stage for h in evs),
            f"{rid}: {kind} detected in {[h.stage for h in evs]} (expected {stage})")
    for rid, want in exp.get("status", {}).items():
        add("status", byid[rid].status == want, f"{rid}: final status {byid[rid].status}")
    for rid, want in exp.get("reason", {}).items():
        add("reason", byid[rid].reason_code == want, f"{rid}: reason {byid[rid].reason_code}")
    for rid, want in exp.get("epoch", {}).items():
        add("epoch", byid[rid].pipeline.path_epoch == want,
            f"{rid}: final path epoch {byid[rid].pipeline.path_epoch}")
    for rid, words in exp.get("not_in_answer", {}).items():
        bad = [w for w in words if w in byid[rid].answer]
        add("no_stale_data", not bad, f"{rid}: old-path text in answer: {bad or 'none'}")
    issued = b.sup.ledger()[0]
    for rid in exp.get("no_items", []):
        mine = [w for w in issued if w.startswith(rid + "/")]
        add("no_dispatch", not mine, f"{rid}: work items issued: {mine or 'none'}")
    for rid in exp.get("no_items_epoch0", []):
        mine = [w for w in issued if w.startswith(rid + "/S4/w")]
        add("no_old_work", not mine, f"{rid}: work items issued on the old path: {mine or 'none'}")
    for rid in exp.get("no_results", []):
        add("no_results", not byid[rid].results, f"{rid}: {len(byid[rid].results)} result(s) kept")
    for rid in exp.get("no_hazard_request", []):
        add("no_hazard", not byid[rid].pipeline.hazards,
            f"{rid}: {len(byid[rid].pipeline.hazards)} hazard(s)")
    for rid in exp.get("action_refused", []):
        acts = [a for a in b.actions if a["request_id"] == rid]
        add("refused", acts and acts[0].get("accepted") is False,
            f"{rid}: action -> {acts[0].get('result') if acts else None}")
    for rid, ms in exp.get("max_latency_ms", {}).items():
        lat = byid[rid].pipeline.latency_ms
        add("no_hang", lat <= ms, f"{rid}: latency {lat:.0f} ms (limit {ms})")
    if "classes" in exp:
        got = sorted(set(h.hazard_class for h in hu.events))
        add("classes", all(c in got for c in exp["classes"]), f"hazard classes seen: {got}")
    # ---- correctness against the reference run
    refs = dict(exp.get("ref", {}))
    if exp.get("ref_all"):
        for q in reqs:
            r = byid[q["request_id"]]
            if r.status in ("cancelled",):
                continue
            acts = [a for a in b.actions if a["request_id"] == q["request_id"] and a.get("accepted")
                    and a["do"] == "amend"]
            refs[q["request_id"]] = acts[-1]["text"] if acts else q["text"]
    ctx = {q["request_id"]: q["context"] for q in reqs}
    good = 0
    for rid, text in refs.items():
        r = byid[rid]
        want = reference(text, ctx[rid])
        ok = (r.route, r.status, r.answer) == want
        good += ok
        if not exp.get("ref_all") or not ok:
            add("correct", ok, f"{rid}: {r.route}/{r.status} == reference for "
                f"\"{text[:40]}\"" + ("" if ok else f" (got {r.answer[:60]!r}, want {want[2][:60]!r})"))
    if exp.get("ref_all"):
        add("correct", good == len(refs), f"{good}/{len(refs)} answers equal their reference "
                                          f"(final text alone, sequential, single-issue)")
    for name, (ok, detail) in b.invariants.items():
        if not ok or name in ("every_item_ends_once", "resources_released"):
            add("recovered", ok, f"{name}: {detail}")
    if all(ok for ok, _ in b.invariants.values()):
        add("recovered", True, f"all {len(b.invariants)} recovery invariants hold")
    return rows


def cmd_hazards(a) -> int:
    out, dia = Path(a.out), Path(a.diagrams) / "p16"
    out.mkdir(parents=True, exist_ok=True)
    only = set(a.only.split(",")) if a.only else None
    results, total_ok = [], 0
    chosen = [s for s in SCENARIOS if not only or s["id"] in only]
    keep = {}
    print(f"Hazard matrix: {len(chosen)} scenario(s), each run {a.repeat}x "
          f"(determinism: same hazard signature every run)")
    print(LINE)
    for sc in chosen:
        sigs, b, reqs = [], None, None
        for _ in range(a.repeat):
            b, reqs = run_scenario(sc)
            sigs.append(signature(sc, b))
        rows = check(sc, b, reqs)
        keep[sc["id"]] = b
        same = all(s == sigs[0] for s in sigs)
        rows.append(("deterministic", same, f"{a.repeat} run(s), identical hazard signature: {same}"))
        ok = all(r[1] for r in rows)
        total_ok += ok
        print(f"[{'PASS' if ok else 'FAIL'}] {sc['id']} {sc['cls']:<10} {sc['title']}")
        for name, good, detail in rows:
            if a.verbose or not good or name in ("detected", "before", "order", "never",
                                                 "correct", "grant_order", "asked_order"):
                print(f"        {'ok ' if good else 'BAD'} {name:<13} {detail}")
        if a.verbose:
            print(hazard_text(b.responses))
            for r in b.responses:
                print(f"        {r.request_id}: {' -> '.join(r.pipeline.status_history)}")
                print(f"           answer: {r.answer[:110]}")
        results.append({"id": sc["id"], "class": sc["cls"], "title": sc["title"], "passed": ok,
                        "checks": [{"check": n, "ok": g, "detail": d} for n, g, d in rows],
                        "hazards": [h.model_dump(mode="json") for r in b.responses
                                    for h in r.pipeline.hazards],
                        "responses": [{"request_id": r.request_id, "status": r.status,
                                       "route": r.route, "epoch": r.pipeline.path_epoch,
                                       "history": r.pipeline.status_history,
                                       "answer": r.answer,
                                       "stages": [e.model_dump(mode="json")
                                                  for e in r.pipeline.stages]}
                                      for r in b.responses],
                        "actions": b.actions, "invariants": {k: list(v) for k, v in
                                                             b.invariants.items()},
                        "metrics": {k: v for k, v in b.metrics().items() if k != "violations"}})
        if sc["id"] in ("H01", "H02", "H04", "H06", "H07", "H08", "H15", "H16", "H18", "H20", "H22"):
            hazard_png(b.responses, dia / f"hazard_timing_{sc['id']}.png",
                       f"{sc['id']} ({sc['cls']}): {sc['title']}",
                       "measured run; stage bars as in Project 15, thin bars = hazard "
                       "from detection to resolution")
    if "H07" in keep and "H08" in keep:
        forwarding_png([("H07 forwarding OFF", keep["H07"], "Q-H07"),
                        ("H08 forwarding ON", keep["H08"], "Q-H08")],
                       dia / "data_forwarding_items.png")
    print(LINE)
    print(f"RESULT: {total_ok}/{len(chosen)} hazard scenarios passed")
    (out / "hazard_results.json").write_text(guards.redact(json.dumps(results, indent=2,
                                                                       default=str)), "utf-8")
    md = ["# Korra hazard matrix (Project 16)", "",
          f"Scenarios: {len(chosen)} · passed: {total_ok} · each run {a.repeat}x "
          "(identical hazard signature required)", "",
          "| ID | Class | Scenario | Hazards detected -> resolution | Final | Result |",
          "|---|---|---|---|---|---|"]
    for x in results:
        hz = "; ".join(sorted({f"{h['hazard_class']}/{h['kind']} -> {h['resolution']}"
                               for h in x["hazards"]})) or "none"
        fin = ", ".join(f"{r['request_id']}: {r['status']}" + (f" (e{r['epoch']})" if r["epoch"] else "")
                        for r in x["responses"])
        if len(x["responses"]) > 4:
            st = {}
            for r in x["responses"]:
                st[r["status"]] = st.get(r["status"], 0) + 1
            fin = ", ".join(f"{v} {k}" for k, v in st.items())
        md.append(f"| {x['id']} | {x['class']} | {x['title']} | {hz} | {fin} | "
                  f"{'PASS' if x['passed'] else 'FAIL'} |")
    md += ["", "## Checks per scenario", ""]
    for x in results:
        md.append(f"### {x['id']} {x['title']}")
        md += [f"- {'ok' if c['ok'] else '**FAILED**'} `{c['check']}` {c['detail']}"
               for c in x["checks"]]
        md.append("")
    (out / "hazard_report.md").write_text(guards.redact("\n".join(md)), encoding="utf-8")
    print(f"Wrote {out / 'hazard_report.md'}, {out / 'hazard_results.json'}, timing PNGs in {dia}")
    return 0 if total_ok == len(chosen) else 2


# ======================================================================= evaluation
def _batch(reqs, mode="overlapped", **cfg):
    return Pipeline(PipelineConfig(log_routes=False, **cfg)).run(reqs, mode)


def _lat(b, rid=None):
    xs = [r.pipeline.latency_ms for r in b.responses if rid is None or r.request_id == rid]
    return statistics.mean(xs) if xs else 0.0


def _haz_cost(b, cls=None, kind=None):
    return sum(h.cost_ms for h in b.hu.events if (cls is None or h.hazard_class == cls)
               and (kind is None or h.kind == kind))


def _avg(fn, n):
    vals = [fn() for _ in range(n)]
    keys = vals[0].keys()
    return {k: round(statistics.mean(v[k] for v in vals), 1) for k in keys}


def cmd_hazard_eval(a) -> int:
    out, dia = Path(a.out), Path(a.diagrams) / "p16"
    out.mkdir(parents=True, exist_ok=True)
    n = a.repeat
    wl = [{"context": c.get("context"), "text": c["request"]}
          for c in json.loads(Path("tests/workload.json").read_text(encoding="utf-8"))]
    st50 = {s: 50 for s in ("intake", "classify", "dispatch", "process", "synthesize")}
    res, md = {}, ["# Cost of hazard management (Project 16, measured)", "",
                   f"Every number is the mean of {n} run(s). `stage_ms` is SIMULATED service time "
                   "per stage (it stands in for work such as a model call, as in Project 15); "
                   "`writeback_ms` is SIMULATED commit latency (validate, redact, store a result).",
                   ""]

    def table(title, rows, cols, note):
        md.extend([f"## {title}", "", "| " + " | ".join(["policy"] + cols) + " |",
                   "|" + "---|" * (len(cols) + 1)])
        for name, v in rows.items():
            md.append("| " + " | ".join([name] + [str(v[c]) for c in cols]) + " |")
        md.extend(["", note, ""])
        print(LINE); print(title); print(LINE)
        print(f"{'policy':<44}" + "".join(f"{c:>18}" for c in cols))
        for name, v in rows.items():
            print(f"{name:<44}" + "".join(f"{v[c]:>18}" for c in cols))
        print(note)

    # ---- E1 structural: one database connection vs two
    def e1(cap, workers=2):
        def f():
            b = _batch(wl, stage_ms=st50, capacity={"student_db": cap}, process_workers=workers)
            m = b.metrics()
            return {"throughput req/s": m["throughput_rps"], "mean latency ms": _lat(b),
                    "structural hazards": m["hazards"]["by_class"].get("structural", 0),
                    "stall ms total": _haz_cost(b, "structural")}
        return _avg(f, n)
    rows = {"student_db capacity 1 (Project 15/16 default)": e1(1),
            "student_db capacity 2 (what-if: 2nd connection)": e1(2),
            "capacity 1, one S4 worker (no overlap in S4)": e1(1, 1)}
    res["E1_structural"] = rows
    table("E1 Structural hazards: 10-request workload, overlapped, 50 ms/stage",
          rows, ["throughput req/s", "mean latency ms", "structural hazards", "stall ms total"],
          "Every structural hazard is a stall: correctness is kept (max 1 user of student_db) "
          "and the price is waiting time. A second connection slot removes most stalls; one S4 "
          "worker removes them too, but only because S4 no longer overlaps at all, so "
          "throughput drops.")

    # ---- E2 data: forwarding / multi-issue
    dep = [{"context": I, "text": DEPENDENT}] * 6
    ind = [{"context": I, "text": INDEPENDENT}] * 6

    def e2(reqs, **cfg):
        def f():
            b = _batch(reqs, stage_ms={"process": 40}, writeback_ms=30, **cfg)
            m = b.metrics()
            return {"throughput req/s": m["throughput_rps"], "mean latency ms": _lat(b),
                    "data hazards": m["hazards"]["by_class"].get("data", 0),
                    "data stall ms total": _haz_cost(b, "data")}
        return _avg(f, n)
    rows = {"dependent C1: single-issue (Project 15)": e2(dep, multi_issue=False),
            "dependent C1: multi-issue, forwarding OFF": e2(dep, forwarding=False),
            "dependent C1: multi-issue, forwarding ON": e2(dep, forwarding=True),
            "independent C2: single-issue (Project 15)": e2(ind, multi_issue=False),
            "independent C2: multi-issue": e2(ind)}
    res["E2_data"] = rows
    table("E2 Data hazards: 6 identical requests, overlapped, 40 ms process + 30 ms write-back",
          rows, ["throughput req/s", "mean latency ms", "data hazards", "data stall ms total"],
          "Single-issue never sees a data hazard (the consumer simply runs after the producer "
          "committed). Multi-issue starts the consumer early, so the RAW hazard must be "
          "detected; with forwarding the consumer gets the value at publish time and skips the "
          "write-back wait. Multi-issue pays off most for independent requests (the two items "
          "overlap); for dependent ones the dependency itself limits the overlap.")

    # ---- E3 control: where the amendment arrives decides what it costs
    def one(req, **cfg):
        b = _batch([req], **cfg)
        r = b.responses[0]
        return b, r

    def e3(kind):
        def f():
            st = {s: 30 for s in ("intake", "classify", "dispatch", "process", "synthesize")}
            if kind == "none":
                b, r = one(R("Q-E3", ANALYZE), stage_ms=st)
            elif kind == "S2":
                b, r = one(R("Q-E3", ROSTER_475, actions=[
                    {"when": "working:classify:{rid}", "do": "amend", "text": ANALYZE}]), stage_ms=st)
            elif kind == "S4":
                b, r = one(R("Q-E3", ROSTER_475, actions=[
                    {"when": "granted:{rid}/S4/w0:student_db", "do": "amend", "text": ANALYZE}]),
                    stage_ms=st)
            elif kind == "S5":
                b, r = one(R("Q-E3", ROSTER_475, actions=[
                    {"when": "working:synthesize:{rid}", "do": "amend", "text": ANALYZE}]),
                    stage_ms=st)
            elif kind == "cancel":
                b, r = one(R("Q-E3", ROSTER_475, actions=[
                    {"when": "granted:{rid}/S4/w0:student_db", "do": "cancel"}]), stage_ms=st)
            elif kind == "retry":
                b, r = one(R("Q-E3", ANALYZE, {"classify": {"fail_times": 1}}), stage_ms=st)
            stages_run = len(r.pipeline.stages)
            wasted = sum(h.cost_ms for h in r.pipeline.hazards
                         if h.kind in ("route_changed", "request_cancelled"))
            return {"latency ms": r.pipeline.latency_ms, "stages run": stages_run,
                    "wasted work ms": wasted, "squashed items": len(r.pipeline.squashed_items)}
        return _avg(f, n)
    rows = {"no hazard (reference: analyze file)": e3("none"),
            "decision fails once -> retry": e3("retry"),
            "amend during S2 -> reroute at S3 entry": e3("S2"),
            "amend during S4 -> flush + reroute": e3("S4"),
            "amend at S5 entry -> flush + replay S2-S4": e3("S5"),
            "cancel during S4 -> flush": e3("cancel")}
    res["E3_control"] = rows
    table("E3 Control hazards: one request, 30 ms/stage; amended to 'Analyze samples/grade_calc.py'",
          rows, ["latency ms", "stages run", "wasted work ms", "squashed items"],
          "The later the path changes, the more work is thrown away (like a branch resolved "
          "late in a deeper pipeline): an amendment seen before S3 costs only the S2 that "
          "already ran; one seen in S4 or S5 flushes finished work and replays S2..S4. A cancel "
          "is cheapest for the pipeline (no replay) and ends with one 'cancelled' response.")

    # ---- E4 integrated: clean workload vs the hazard-heavy batch
    sc22 = next(s for s in SCENARIOS if s["id"] == "H22")

    def e4(heavy):
        def f():
            reqs = integrated_requests() if heavy else [
                R(f"Q-E4-{i:02d}", q["text"], ctx=q["context"]) for i, q in enumerate(wl)]
            b = _batch(reqs, **sc22["config"])
            m = b.metrics()
            hz = m["hazards"]
            return {"requests": len(reqs), "throughput req/s": m["throughput_rps"],
                    "mean latency ms": _lat(b), "hazards": hz["total"],
                    "hazard cost ms": round(sum(hz["cost_ms_by_class"].values()), 1),
                    "invariants ok": int(m["invariants_ok"])}
        return _avg(f, n)
    rows = {"10-request workload (Project 15)": e4(False),
            "H22 integrated batch (15 requests, all classes)": e4(True)}
    res["E4_integrated"] = rows
    table("E4 Integrated: overlapped, 20 ms/stage", rows,
          ["requests", "throughput req/s", "mean latency ms", "hazards", "hazard cost ms",
           "invariants ok"],
          "Hazard handling keeps every answer correct; the cost shows up as stall and replay "
          "time, so latency rises while throughput stays close to the clean workload.")
    (out / "hazard_eval.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    (out / "hazard_eval.md").write_text("\n".join(md), encoding="utf-8")
    _eval_png(res, dia / "hazard_eval.png")
    print(f"Wrote {out / 'hazard_eval.md'}, {out / 'hazard_eval.json'}, {dia / 'hazard_eval.png'}")
    return 0


def _eval_png(res, path: Path) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.6))
    specs = [("E1_structural", "stall ms total", "E1 structural: stall time (ms)", "#d62728"),
             ("E2_data", "mean latency ms", "E2 data: mean latency (ms)", "#1f77b4"),
             ("E3_control", "latency ms", "E3 control: latency of the request (ms)", "#2ca02c")]
    for ax, (key, col, title, color) in zip(axes, specs):
        rows = res[key]
        names = list(rows)
        vals = [rows[k][col] for k in names]
        ax.barh(range(len(names)), vals, color=color)
        ax.set_yticks(range(len(names)))
        ax.set_yticklabels([nm.replace(" (", "\n(") for nm in names], fontsize=7)
        ax.invert_yaxis()
        for i, v in enumerate(vals):
            ax.text(v, i, f" {v:.0f}", va="center", fontsize=7)
        ax.set_title(title, fontsize=9, loc="left")
        ax.grid(axis="x", alpha=0.3)
    fig.suptitle("Cost of hazard management (measured, mean of repeated runs)", x=0.01,
                 ha="left", fontsize=11)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)


def forwarding_png(cases, path: Path) -> None:
    """Work-item timeline of the C1 data dependency, drawn from hazard-unit signal
    times: when each item was issued, got its resource, published, committed."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    col = {"wait": "#cccccc", "stall": "#1f77b4", "work": "#B279A2", "wb": "#F2CF5B"}
    fig, axes = plt.subplots(len(cases), 1, figsize=(11, 1.6 * len(cases) + 0.9), sharex=True)
    for ax, (label, b, rid) in zip(axes, cases):
        sig = b.hu.signal_ms
        w0, w1 = f"{rid}/S4/w0", f"{rid}/S4/w1"
        g0 = sig.get(f"granted:{w0}:samples_store", sig.get(f"issued:{w0}"))
        segs = {0: [("wait", sig[f"issued:{w0}"], g0), ("work", g0, sig[f"published:{w0}"]),
                    ("wb", sig[f"published:{w0}"], sig[f"committed:{w0}"])],
                1: [("stall", sig[f"issued:{w1}"], sig[f"granted:{w1}:student_db"]),
                    ("work", sig[f"granted:{w1}:student_db"], sig[f"published:{w1}"]),
                    ("wb", sig[f"published:{w1}"], sig[f"committed:{w1}"])]}
        for y, ss in segs.items():
            for kind, a, z in ss:
                ax.barh(y, max(z - a, 0.3), left=a, color=col[kind], edgecolor="black", lw=0.4)
        ev = [h for h in b.hu.events if h.kind == "raw_pending_producer"][0]
        ax.text(sig[f"committed:{w1}"] + 2, 1, f"{ev.resolution}: stalled {ev.cost_ms:.0f} ms;"
                f" request latency {b.responses[0].pipeline.latency_ms:.0f} ms", va="center",
                fontsize=8)
        ax.set_yticks([0, 1])
        ax.set_yticklabels(["w0 code.extract_references\n(producer)",
                            "w1 database.verify_references\n(consumer)"], fontsize=8)
        ax.invert_yaxis()
        ax.set_title(label, fontsize=9, loc="left")
        ax.grid(axis="x", alpha=0.3)
    axes[-1].set_xlabel("ms since the batch started (measured signal times); 40 ms simulated "
                        "work per item, 60 ms simulated write-back")
    fig.legend(handles=[Patch(color=col["stall"], label="consumer stalled (RAW hazard)"),
                        Patch(color=col["work"], label="agent work (resource held)"),
                        Patch(color=col["wb"], label="write-back (commit)"),
                        Patch(color=col["wait"], label="resource claim")],
               loc="lower center", ncol=4, fontsize=7, frameon=False)
    fig.suptitle("Data hazard: forwarding lets the consumer start before the producer's commit",
                 x=0.01, ha="left", fontsize=10)
    fig.tight_layout(rect=(0, 0.06, 1, 0.95))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=130)
    plt.close(fig)
