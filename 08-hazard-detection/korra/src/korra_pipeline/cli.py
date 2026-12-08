"""
Filename: cli.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15

    korra-pipe ask      --role R [--name N] [--email E] [--json] "request"   one request, full stage trace
    korra-pipe batch    --mode sequential|overlapped [--workload F] [--stage-ms N]
    korra-pipe compare  [--workload F] [--stage-ms N] [--out evidence]      sequential vs overlapped,
                                                                           throughput + latency + timing diagrams
    korra-pipe validate [--cases tests/pipeline_cases.json] [--out evidence] full test matrix
    korra-pipe coordination                                                 supervisor/resource rules, verbose
    korra-pipe export-schemas [--out contracts]

Project 16 (hazards):
    korra-pipe ask ... [--amend "new text" --at <signal>] [--cancel-at <signal>]
                       one request with a scripted control hazard; signals look like
                       "granted:{rid}/S4/w0:student_db", "working:classify:{rid}"
    korra-pipe hazards [--repeat 3] [--only H06,H15] [--verbose]   deterministic hazard matrix
    korra-pipe hazard-eval [--repeat 3]                            cost of hazard management
    korra-pipe mp ...      Project 14 CLI (korra-mp) still works
    korra-pipe legacy ...  Project 12 CLI still works

Exit status: 0 ok, 1 error, 2 validation failures.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

from korra_pipeline import contracts as pc
from korra_pipeline.pipeline import Pipeline, PipelineConfig
from korra_pipeline.resources import ResourceManager
from korra_pipeline.stages import StageConfig, Stages
from korra_pipeline.supervisor import PipelineViolation, Supervisor
from korra_pipeline.timing import png_diagram, text_diagram
from korra_react import guards

LINE = "-" * 78
I = {"user_role": "instructor", "user_name": "Prof Nunez"}


def _req(c: dict) -> dict:
    return {"context": c.get("context") or {}, "text": c.get("request"),
            "faults": c.get("faults")}


def print_trace(r: pc.PipelineResponse) -> None:
    p = r.pipeline
    print(f"REQUEST ID   : {r.request_id}   (seq {r.seq}, mode {p.mode}, path epoch {p.path_epoch})")
    print(f"STATUS PATH  : {' -> '.join(p.status_history)}")
    print("STAGES       :")
    for e in p.stages:
        print(f"  {e.stage_instance:<24} {e.stage:<10} {e.status:<8} "
              f"{e.start_ms:>8.1f} -> {e.end_ms:>8.1f} ms  {e.note}")
    for w in p.resource_waits:
        print(f"  RESOURCE WAIT: {w.work_item} waited {w.waited_ms} ms for {w.resource} "
              f"(held by {w.holder})")
    for h in p.hazards:
        who = h.work_item or h.request_id
        print(f"  HAZARD {h.hazard_id}: {h.hazard_class}/{h.kind} at {h.stage} ({who}) "
              f"detected {h.detected_ms:.1f} ms -> {h.resolution} at {h.resolved_ms or 0:.1f} ms "
              f"(cost {h.cost_ms:.0f} ms) {h.note}")
    if p.squashed_items:
        print(f"SQUASHED     : {', '.join(p.squashed_items)}")
    if p.failed_stage:
        print(f"FAILED STAGE : {p.failed_stage.stage} / {p.failed_stage.code}: "
              f"{p.failed_stage.message}")
    ro = r.routing
    if ro.get("plan"):
        print(f"ROUTE        : {r.route} (rule {ro.get('rule')})  PLAN {' -> '.join(ro['plan'])}")
    else:
        print(f"ROUTE        : {r.route}" + (f" (rule {ro.get('rule')})" if ro.get("rule") else ""))
    for res in r.results:
        err = f"  error={res.error.code}" if res.error else ""
        print(f"  step {res.step}: {res.path:<8} {res.operation:<18} {res.status:<9} "
              f"{res.elapsed_ms:>7} ms{err}")
    print(f"FINAL        : {r.status}" + (f"  reason_code={r.reason_code}" if r.reason_code else ""))
    print(f"ANSWER       : {r.answer}")
    print(f"LATENCY      : {p.latency_ms} ms")


# ================================================================ ask / batch
def cmd_ask(a) -> int:
    ctx = {"user_name": a.name, "user_role": a.role, "user_email": a.email}
    req = {"context": ctx, "text": a.request, "request_id": "Q-ASK"}
    acts = []
    if a.amend:
        acts.append({"when": a.at, "do": "amend", "text": a.amend})
    if a.cancel_at:
        acts.append({"when": a.cancel_at, "do": "cancel"})
    if acts:
        req["actions"] = acts
        if a.hold:                     # keep the first item busy until the action happened
            req["faults"] = {"items": {"w0": {"gate": "action_done:Q-ASK"}}}
    cfg = PipelineConfig(stage_ms={s: a.stage_ms for s in pc.STAGES} if a.stage_ms else None)
    b = Pipeline(cfg).run_sequential([req])
    r = b.responses[0]
    for x in b.actions:
        print(f"ACTION       : {x['do']} when '{x['when']}' -> {x.get('result')}")
    print_trace(r)
    if b.invariants:
        bad = [k for k, (ok, _) in b.invariants.items() if not ok]
        print(f"RECOVERY     : {len(b.invariants) - len(bad)}/{len(b.invariants)} invariants hold"
              + (f" (failed: {bad})" if bad else ""))
    if a.json:
        print("FINAL RESPONSE (PipelineResponse)")
        print(guards.redact(json.dumps(r.model_dump(mode="json"), indent=2, default=str)))
    return 0


def _stage_ms(n: float) -> dict:
    return {s: n for s in pc.STAGES}


def _load_workload(path) -> list[dict]:
    return [_req(c) for c in json.loads(Path(path).read_text(encoding="utf-8"))]


def cmd_batch(a) -> int:
    reqs = _load_workload(a.workload)
    cfg = PipelineConfig(stage_ms=_stage_ms(a.stage_ms), queue_capacity=a.queue,
                         process_workers=a.workers)
    b = Pipeline(cfg).run(reqs, a.mode)
    for r in b.responses:
        print(f"  seq {r.seq}  {r.request_id}  {r.route:<11} {r.status:<19} "
              f"{str(r.reason_code):<14} latency {r.pipeline.latency_ms:>7.1f} ms")
    print(LINE)
    print(text_diagram(b.responses))
    print(LINE)
    print(json.dumps(b.metrics(), indent=2))
    return 0


# ================================================================ compare
def _summary_rows(batches):
    rows = []
    for b in batches:
        m = b.metrics()
        rows.append(f"| {b.mode} | {m['requests']} | {m['makespan_ms']:.0f} | "
                    f"{m['throughput_rps']} | {m['latency_ms']['mean']:.0f} | "
                    f"{m['latency_ms']['min']:.0f} | {m['latency_ms']['max']:.0f} | "
                    f"{m['resources']['student_db']['conflicts']} | {m['stalls']} |")
    return rows


def cmd_compare(a) -> int:
    reqs = _load_workload(a.workload)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    report, results = [], {}
    for label, ms in (("simulated", a.stage_ms), ("real", 0)):
        cfg = PipelineConfig(stage_ms=_stage_ms(ms), queue_capacity=a.queue,
                             process_workers=a.workers)
        seq = Pipeline(cfg).run_sequential(reqs)
        ovl = Pipeline(cfg).run_overlapped(reqs)
        ms_seq, ms_ovl = seq.metrics(), ovl.metrics()
        same = [r.answer for r in seq.responses] == [r.answer for r in ovl.responses]
        n, k = len(reqs), len(pc.STAGES)
        st = ms_seq["stage_avg_ms"]
        ideal_seq = n * sum(st.values())
        bottleneck = max(st.values())
        ideal_pipe = sum(st.values()) + (n - 1) * bottleneck
        title = (f"{label.upper()} stage time: "
                 + (f"{ms:.0f} ms simulated service time per stage + real agent work"
                    if ms else "real agent work only (no simulated time)"))
        print(LINE); print(title); print(LINE)
        for b in (seq, ovl):
            print(f"[{b.mode}]")
            print(text_diagram(b.responses))
            print()
        print("| mode | requests | makespan ms | throughput req/s | mean latency ms | "
              "min | max | student_db conflicts | queue stalls |")
        print("|---|---|---|---|---|---|---|---|---|")
        rows = _summary_rows([seq, ovl])
        print("\n".join(rows))
        speedup = ms_seq["makespan_ms"] / ms_ovl["makespan_ms"] if ms_ovl["makespan_ms"] else 0
        lat_ratio = (ms_ovl["latency_ms"]["mean"] / ms_seq["latency_ms"]["mean"]
                     if ms_seq["latency_ms"]["mean"] else 0)
        print(f"throughput speedup (sequential makespan / overlapped makespan): {speedup:.2f}x")
        print(f"mean single-request latency, overlapped vs sequential: {lat_ratio:.2f}x")
        print(f"ideal (k={k} stages, measured stage averages {st}): sequential ~ n*sum(t) = "
              f"{ideal_seq:.0f} ms; pipelined ~ sum(t) + (n-1)*max(t) = {ideal_pipe:.0f} ms "
              f"-> ideal speedup {ideal_seq / ideal_pipe if ideal_pipe else 0:.2f}x")
        print(f"identical answers in both modes: {same}")
        print(f"resource use (overlapped): {json.dumps(ms_ovl['resources'])}")
        png = png_diagram([seq, ovl], Path(a.diagrams) / f"pipeline_timing_{label}.png", title)
        print(f"timing diagram: {png}")
        results[label] = {"stage_ms": ms, "sequential": ms_seq, "overlapped": ms_ovl,
                          "speedup": round(speedup, 2), "latency_ratio": round(lat_ratio, 2),
                          "ideal_speedup": round(ideal_seq / ideal_pipe, 2) if ideal_pipe else 0,
                          "identical_answers": same,
                          "timeline": {"sequential": [r.pipeline.model_dump(mode="json")
                                                      for r in seq.responses],
                                       "overlapped": [r.pipeline.model_dump(mode="json")
                                                      for r in ovl.responses]}}
        report += [f"## {title}", "", "| mode | requests | makespan ms | throughput req/s | "
                   "mean latency ms | min | max | student_db conflicts | queue stalls |",
                   "|---|---|---|---|---|---|---|---|---|", *rows, "",
                   f"- throughput speedup: **{speedup:.2f}x**; mean latency overlapped / "
                   f"sequential: **{lat_ratio:.2f}x**",
                   f"- ideal pipelined speedup from the measured stage averages: "
                   f"{ideal_seq / ideal_pipe if ideal_pipe else 0:.2f}x",
                   f"- identical answers in both modes: {same}",
                   f"- timing diagram: `diagrams/pipeline_timing_{label}.png`", "",
                   "```", "[sequential]", text_diagram(seq.responses), "", "[overlapped]",
                   text_diagram(ovl.responses), "```", ""]
    (out / "throughput.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    (out / "throughput_report.md").write_text(
        "# Sequential vs overlapped pipeline (measured)\n\n" + "\n".join(report), encoding="utf-8")
    print(f"wrote {out / 'throughput.json'} and {out / 'throughput_report.md'}")
    return 0


# ================================================================ coordination checks
def _fresh(timeout_s=10.0, mode="sequential"):
    sup = Supervisor()
    res = ResourceManager(timeout_s=timeout_s)
    return sup, res, Stages(sup, res, StageConfig(log_routes=False), mode=mode)


def _through(st: Stages, sup: Supervisor, text: str, ctx=None, upto="dispatch"):
    state = sup.admit()
    rec = {"context": ctx or I, "text": text}
    for s in pc.STAGES:
        rec = st.run(s, state.request_id, rec)
        if s == upto:
            break
    return state, rec


def chk_duplicate_dispatch():
    sup, res, st = _fresh()
    state, rec = _through(st, sup, "Who is enrolled in COMPE475?", upto="classify")
    first = st.run("dispatch", state.request_id, rec)
    second = st.run("dispatch", state.request_id, rec)          # same record again
    ok = (not first.get("failed_stage") and second["failed_stage"]["code"] == "duplicate_dispatch"
          and len(first["work_items"]) == 1 and sup.violations[-1]["code"] == "duplicate_dispatch")
    return ok, (f"first dispatch issued {len(first['work_items'])} item(s); second dispatch -> "
                f"{second['failed_stage']['code']}: {second['failed_stage']['message']}")


def chk_duplicate_completion():
    b = Pipeline(PipelineConfig(log_routes=False)).run_sequential(
        [{"context": I, "text": "List all courses"}])
    r = b.responses[0]
    try:
        fake = r.model_copy(update={"answer": "overwritten"})
        b.sup.complete(fake)
        return False, "second completion was accepted"
    except PipelineViolation as v:
        kept = b.sup.requests[r.request_id].response.answer == r.answer
        return v.code == "duplicate_completion" and kept, f"{v.code}: {v.message}; original kept: {kept}"


def chk_duplicate_request():
    sup = Supervisor()
    sup.admit("Q-test-1")
    try:
        sup.admit("Q-test-1")
        return False, "accepted twice"
    except PipelineViolation as v:
        return v.code == "duplicate_request", f"{v.code}: {v.message}"


def chk_illegal_transition():
    sup = Supervisor()
    s = sup.admit()
    try:
        sup.transition(s.request_id, "completed")
        return False, "received -> completed was accepted"
    except PipelineViolation as v:
        return sup.status(s.request_id) == "received", f"{v.code}: {v.message}"


def chk_resource_conflict():
    reqs = [{"context": I, "text": t} for t in
            ["Who is enrolled in COMPE475?", "Who is enrolled in CS101?", "List all courses",
             "Tell me about student Carol Davis", "Who is enrolled in MATH150?",
             "List all students"]]
    b = Pipeline(PipelineConfig(stage_ms={"process": 60}, process_workers=2,
                                log_routes=False)).run_overlapped(reqs)
    db = b.metrics()["resources"]["student_db"]
    waits = [w for r in b.responses for w in r.pipeline.resource_waits]
    ok = db["max_in_use"] == 1 and db["conflicts"] >= 1 and all(r.status == "answered"
                                                                for r in b.responses)
    eg = waits[0] if waits else None
    return ok, (f"student_db: max users at once {db['max_in_use']} (capacity 1), "
                f"{db['conflicts']} conflict(s), {db['total_wait_ms']} ms waited"
                + (f"; e.g. {eg.work_item} waited {eg.waited_ms} ms while {eg.holder} held it"
                   if eg else ""))


def chk_in_order_output():
    reqs = [{"context": I, "text": "List all courses", "faults": {"process": {"delay_ms": 400}}},
            {"context": I, "text": "Analyze samples/grade_calc.py"},
            {"context": I, "text": "How many lines and words are in samples/clamp.c?"},
            {"context": I, "text": "Who is enrolled in CS101?"}]
    b = Pipeline(PipelineConfig(process_workers=2, log_routes=False)).run_overlapped(reqs)
    order = [r.seq for r in b.responses]
    st = sorted(b.sup.requests.values(), key=lambda s: s.seq)
    finished_first = st[1].completed_ms < st[0].completed_ms
    return order == [0, 1, 2, 3] and finished_first, (
        f"S5 finished seq 1 at {st[1].completed_ms:.0f} ms before seq 0 at "
        f"{st[0].completed_ms:.0f} ms; output order {order}")


def chk_backpressure_block():
    reqs = [{"context": I, "text": "Analyze samples/grade_calc.py"}] * 8
    b = Pipeline(PipelineConfig(stage_ms={"process": 80}, process_workers=1, queue_capacity=1,
                                log_routes=False)).run_overlapped(reqs)
    m = b.metrics()
    ok = m["stalls"] > 0 and len(b.responses) == 8 and all(r.status == "answered"
                                                           for r in b.responses)
    by = {}
    for s in b.stalls:
        by[s["stage"]] = by.get(s["stage"], 0) + 1
    return ok, (f"queue capacity 1, slow S4: {m['stalls']} stall(s) ({m['stall_ms']} ms) by "
                f"stage {by}; all 8 answered, none lost")


def chk_backpressure_reject():
    reqs = [{"context": I, "text": "List all courses"}] * 6
    b = Pipeline(PipelineConfig(stage_ms={"intake": 120}, admission_capacity=1,
                                admission_policy="reject", log_routes=False)).run_overlapped(reqs)
    busy = [r for r in b.responses if r.reason_code == "pipeline_busy"]
    ok = len(b.responses) == 6 and busy and any(r.status == "answered" for r in b.responses)
    return bool(ok), (f"admission capacity 1, policy reject: {len(b.responses) - len(busy)} "
                      f"answered, {len(busy)} pipeline_busy (seq "
                      f"{[r.seq for r in busy]}); every request got exactly one response")


def chk_resource_timeout():
    sup, res, st = _fresh(timeout_s=0.25)
    hold = threading.Event()

    def holder():
        with res.claim(["student_db"], "Q-holder", "Q-holder/S4/w0"):
            hold.set()
            time.sleep(1.0)
    t = threading.Thread(target=holder, daemon=True); t.start(); hold.wait()
    state, rec = _through(st, sup, "Who is enrolled in COMPE475?", upto="process")
    rec = st.run("synthesize", state.request_id, rec)
    r = pc.PipelineResponse(**rec)
    t.join()
    ok = r.status == "incomplete" and r.reason_code == "stage_timeout"
    return ok, f"{r.status}/{r.reason_code}: {r.pipeline.failed_stage.message}"


def chk_same_answers():
    reqs = _load_workload("tests/workload.json")
    cfg = PipelineConfig(log_routes=False)
    a = Pipeline(cfg).run_sequential(reqs)
    b = Pipeline(cfg).run_overlapped(reqs)
    same = [(r.route, r.status, r.answer) for r in a.responses] == \
           [(r.route, r.status, r.answer) for r in b.responses]
    return same, f"{len(a.responses)} requests; route/status/answer identical: {same}"


CHECKS = {k[4:]: v for k, v in globals().items() if k.startswith("chk_")}


def cmd_coordination(a) -> int:
    fails = 0
    for name, fn in CHECKS.items():
        ok, detail = fn()
        fails += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<22} {detail}")
    return 0 if not fails else 2


# ================================================================ validate
def _check_request(case: dict, r: pc.PipelineResponse, agent_calls: int) -> list[str]:
    from korra_multipath.cli import check_case
    exp, fails = case["expect"], []
    d = r.model_dump(mode="json")
    p14 = {k: v for k, v in exp.items() if k in ("route", "status", "reason_code", "paths",
                                                   "rule", "step_status", "answer_excludes",
                                                   "answer_includes_all")}
    fails += [f for f in check_case({"expect": p14}, d) if "contract" not in f]
    st = r.pipeline.stages
    if "stage_order" in exp and [e.stage for e in st] != exp["stage_order"]:
        fails.append(f"stage order {[e.stage for e in st]}")
    if "stage_status" in exp and [e.status for e in st] != exp["stage_status"]:
        fails.append(f"stage statuses {[e.status for e in st]} != {exp['stage_status']}")
    if "history" in exp and r.pipeline.status_history != exp["history"]:
        fails.append(f"status history {r.pipeline.status_history}")
    if "failed_stage" in exp:
        got = r.pipeline.failed_stage.stage if r.pipeline.failed_stage else None
        if got != exp["failed_stage"]:
            fails.append(f"failed stage {got} != {exp['failed_stage']}")
    if "work_items" in exp:
        n = len(r.results) if r.status != "incomplete" else None
        if n is not None and n != exp["work_items"]:
            fails.append(f"{n} work item result(s) != {exp['work_items']}")
    if "agent_calls" in exp and agent_calls != exp["agent_calls"]:
        fails.append(f"{agent_calls} agent call(s) != {exp['agent_calls']}")
    if "resources_used" in exp:
        pass   # checked through the batch resource summary below
    ids = [e.stage_instance for e in st]
    if len(ids) != len(set(ids)) or any(not i.startswith(r.request_id + "/S") for i in ids):
        fails.append(f"stage identifiers not unique/well-formed: {ids}")
    try:
        pc.PipelineResponse(**d)
    except Exception as exc:
        fails.append(f"response does not match PipelineResponse: {exc}")
    return fails


def _run_one(case: dict, mode="sequential"):
    original = dict(os.environ)
    for k, v in case.get("env", {}).items():
        if k == "DATABASE_URL" and v == "@bad_database":
            v = original["DATABASE_URL"].rsplit("/", 1)[0] + "/no_such_database"
        os.environ[k] = v
    try:
        c = case.get("config", {})
        cfg = PipelineConfig(stage_ms=c.get("stage_ms"), item_timeout_s=c.get("item_timeout_s", 10))
        b = Pipeline(cfg).run(_req(case) and [_req(case)], mode)
    finally:
        os.environ.clear(); os.environ.update(original)
    r = b.responses[0]
    return b, r


def cmd_validate(a) -> int:
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    rows, results = [], []

    def record(cid, cat, title, ok, got, fails):
        results.append({"id": cid, "category": cat, "title": title, "passed": ok, "got": got,
                        "failures": fails})
        print(f"  [{'PASS' if ok else 'FAIL'}] {cid:<5} {cat:<12} {got:<44} {title}")
        for f in fails:
            print(f"          -> {f}")

    # ---- Part A: every routed Project 14 case, through the pipeline (routing accuracy)
    p14 = [c for c in json.loads(Path(a.p14_cases).read_text(encoding="utf-8")) if "direct" not in c]
    plain = [c for c in p14 if not c.get("env")]
    print(f"Part A: {len(p14)} routed Project 14 cases through the 5-stage pipeline "
          f"({len(plain)} in ONE overlapped batch, {len(p14) - len(plain)} alone with a fault env)")
    print(LINE)
    from korra_multipath.cli import check_case
    b = Pipeline(PipelineConfig()).run_overlapped(
        [{"context": c["context"], "text": c.get("request")} for c in plain])
    got = {r.seq: r for r in b.responses}
    pairs = [(c, got[i]) for i, c in enumerate(plain)]
    pairs += [(c, _run_one({"context": c["context"], "request": c.get("request"),
                            "env": c["env"]})[1]) for c in p14 if c.get("env")]
    route_hits = 0
    for c, r in pairs:
        fails = check_case(c, r.model_dump(mode="json"))
        route_hits += ("route" not in c["expect"]) or (r.route in c["expect"]["route"])
        record(c["id"], c["category"], c["title"], not fails,
               f"{r.route} · {r.status} ({r.reason_code})", fails)
    print(LINE)
    print(f"routing accuracy through the pipeline: {route_hits}/{len(pairs)}")

    # ---- Part B: pipeline-specific cases
    cases = json.loads(Path(a.cases).read_text(encoding="utf-8"))
    print(); print(f"Part B: {len(cases)} pipeline cases (stages, failures, coordination)")
    print(LINE)
    for c in cases:
        if c["kind"] == "check":
            ok, detail = CHECKS[c["check"]]()
            record(c["id"], c["category"], c["title"], ok, detail[:44], [] if ok else [detail])
            results[-1]["detail"] = detail
            continue
        bb, r = _run_one(c)
        calls = sum(1 for e in r.pipeline.stages if e.stage == "process" and e.status == "done")
        fails = _check_request(c, r, calls if r.results else 0)
        if "resources_used" in c["expect"]:
            used = [k for k, v in bb.res.summary().items() if v["uses"] and k != "routing_log"]
            if used != c["expect"]["resources_used"]:
                fails.append(f"resources used {used}")
        record(c["id"], c["category"], c["title"], not fails,
               f"{r.status} ({r.reason_code}) {'/'.join(e.status[0] for e in r.pipeline.stages)}",
               fails)
        results[-1]["trace"] = r.pipeline.model_dump(mode="json")
        results[-1]["answer"] = r.answer
    passed = sum(x["passed"] for x in results)
    print(LINE)
    print(f"RESULT: {passed}/{len(results)} passed  (routing accuracy {route_hits}/{len(pairs)})")
    (out / "pipeline_results.json").write_text(
        guards.redact(json.dumps(results, indent=2, default=str)), encoding="utf-8")
    lines = ["# Korra request pipeline: test matrix", "",
             f"Cases: {len(results)} · passed: {passed} · routing accuracy through the pipeline: "
             f"{route_hits}/{len(pairs)}", "",
             "| ID | Category | Case | Result | Observed |", "|---|---|---|---|---|"]
    for x in results:
        obs = x.get("detail") or x["got"]
        lines.append(f"| {x['id']} | {x['category']} | {x['title']} | "
                     f"{'PASS' if x['passed'] else 'FAIL: ' + '; '.join(x['failures'])} | "
                     f"{obs.replace('|', '/')} |")
    (out / "pipeline_report.md").write_text(guards.redact("\n".join(lines)), encoding="utf-8")
    print(f"Wrote {out / 'pipeline_report.md'} and {out / 'pipeline_results.json'}")
    return 0 if passed == len(results) else 2


def cmd_export_schemas(a) -> int:
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    for name in ("IntakeRecord", "ClassifyRecord", "DispatchRecord", "ProcessRecord",
                 "PipelineResponse", "StageFailure", "StageEvent", "ResourceWait", "WorkItem",
                 "HazardEvent"):
        (out / f"{name}.schema.json").write_text(
            json.dumps(getattr(pc, name).model_json_schema(), indent=2), encoding="utf-8")
        print(f"wrote {out / (name + '.schema.json')}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="korra-pipe")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("ask")
    s.add_argument("--role", required=True); s.add_argument("--name", default="Guest")
    s.add_argument("--email"); s.add_argument("--json", action="store_true")
    s.add_argument("--amend", help="P16: amend the request to this text when --at fires")
    s.add_argument("--at", default="granted:Q-ASK/S4/w0:student_db",
                   help="P16: hazard-unit signal that triggers the amend")
    s.add_argument("--cancel-at", help="P16: cancel the request when this signal fires")
    s.add_argument("--hold", action="store_true",
                   help="P16: hold the first work item until the amend/cancel happened")
    s.add_argument("--stage-ms", type=float, default=0.0)
    s.add_argument("request"); s.set_defaults(fn=cmd_ask)
    from korra_pipeline.hazard_tests import cmd_hazard_eval, cmd_hazards
    s = sub.add_parser("hazards")
    s.add_argument("--repeat", type=int, default=3); s.add_argument("--only")
    s.add_argument("--verbose", action="store_true")
    s.add_argument("--out", default="evidence"); s.add_argument("--diagrams", default="diagrams")
    s.set_defaults(fn=cmd_hazards)
    s = sub.add_parser("hazard-eval")
    s.add_argument("--repeat", type=int, default=3)
    s.add_argument("--out", default="evidence"); s.add_argument("--diagrams", default="diagrams")
    s.set_defaults(fn=cmd_hazard_eval)
    for name, fn in (("batch", cmd_batch), ("compare", cmd_compare)):
        s = sub.add_parser(name)
        if name == "batch":
            s.add_argument("--mode", choices=["sequential", "overlapped"], default="overlapped")
        s.add_argument("--workload", default="tests/workload.json")
        s.add_argument("--stage-ms", type=float, default=50.0 if name == "compare" else 0.0,
                       help="SIMULATED service time added to every stage (ms)")
        s.add_argument("--queue", type=int, default=2); s.add_argument("--workers", type=int, default=2)
        s.add_argument("--out", default="evidence"); s.add_argument("--diagrams", default="diagrams")
        s.set_defaults(fn=fn)
    s = sub.add_parser("validate")
    s.add_argument("--cases", default="tests/pipeline_cases.json")
    s.add_argument("--p14-cases", default="tests/multipath_cases.json")
    s.add_argument("--out", default="evidence"); s.set_defaults(fn=cmd_validate)
    s = sub.add_parser("coordination"); s.set_defaults(fn=cmd_coordination)
    s = sub.add_parser("export-schemas"); s.add_argument("--out", default="contracts/pipeline")
    s.set_defaults(fn=cmd_export_schemas)
    s = sub.add_parser("mp"); s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=lambda a: __import__("korra_multipath.cli", fromlist=["main"]).main(a.rest))
    s = sub.add_parser("legacy"); s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=lambda a: __import__("korra_react.cli", fromlist=["main"]).main(a.rest))
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
