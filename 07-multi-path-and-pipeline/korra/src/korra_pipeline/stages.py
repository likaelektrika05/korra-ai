"""
Filename: stages.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15

The five pipeline stages. Each stage is one function with the same shape:

    stage(record_in: dict) -> record_out: dict

  1. validate the incoming record against the previous stage's contract
     (a bad record -> failed_stage = invalid_stage_input, never an exception)
  2. if the record already failed or was rejected upstream, pass it on
     unchanged (a bubble: the stage does no work, its trace row says "skipped")
  3. do this stage's one job, update the supervisor's RequestStatus
  4. return the next contract's record

    S1 intake      Project 12 RuntimeContext + clean_user_request (reused, not copied)
    S2 classify    Project 14 Decision/Routing agent -> RouteDecision
    S3 dispatch    supervisor issues one WorkItem per plan step (once-only ledger)
                   and states which shared resources each item will claim
    S4 process     runs the work items through the Database Search / Code Analysis
                   agents, holding the claimed resources; dependent items wait for
                   (and read) the earlier item's result
    S5 synthesize  the ONLY stage that writes a final response: Project 14
                   compose_answer() + pipeline trace, then supervisor.complete()

Fault injection (tests and demo only; never reachable from user text):
`faults = {"<stage>": {"raise": true} | {"delay_ms": N} | {"corrupt": true}}`
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from pydantic import ValidationError

from korra_multipath.code_agent import CodeAnalysisAgent
from korra_multipath.contracts import AgentRequest, AgentResult, MultiPathResponse, RouteDecision
from korra_multipath.db_agent import DatabaseSearchAgent
from korra_multipath.formatting import compose_answer
from korra_multipath.router import DecisionRoutingAgent
from korra_pipeline.contracts import (ClassifyRecord, DispatchRecord, IntakeRecord,
                                      PipelineResponse, PipelineTrace, ProcessRecord,
                                      StageFailure, WorkItem)
from korra_pipeline.resources import ResourceManager, ResourceTimeout
from korra_pipeline.supervisor import PipelineViolation, Supervisor
from korra_react import guards
from korra_react.prompts import PromptError, build_context, clean_user_request

ROUTING_LOG = Path(os.getenv("ROUTING_LOG", "evidence/routing_log.jsonl"))
INPUT_MODEL = {"intake": None, "classify": IntakeRecord, "dispatch": ClassifyRecord,
               "process": DispatchRecord, "synthesize": ProcessRecord}


def preview(text: str) -> str:
    import re
    text = re.sub(r"```.*?```", lambda m: f"<code {len(m.group(0))} chars>", text or "",
                  flags=re.DOTALL)
    return guards.redact(" ".join(text.split()))[:120]


def resources_for(path: str, operation: str, params: dict) -> list[str]:
    """Which shared resources a work item needs (declared at dispatch, claimed in S4)."""
    if path == "database":
        return ["student_db"]
    needs = []
    if params.get("file"):
        needs.append("samples_store")
        if operation in ("file_statistics", "analyze_file"):
            needs.append("file_stats_tool")
    return needs


class StageConfig:
    def __init__(self, stage_ms: dict | None = None, item_timeout_s: float = 10.0,
                 log_routes: bool = True):
        # stage_ms: SIMULATED service time per stage (ms), e.g. to stand in for a model
        # call. 0 by default; the throughput demo sets it so stage times are comparable.
        self.stage_ms = {s: 0 for s in ("intake", "classify", "dispatch", "process",
                                        "synthesize")}
        self.stage_ms.update(stage_ms or {})
        self.item_timeout_s = item_timeout_s
        self.log_routes = log_routes


class Stages:
    def __init__(self, supervisor: Supervisor, resources: ResourceManager,
                 config: StageConfig | None = None, mode: str = "sequential"):
        self.sup, self.res = supervisor, resources
        self.cfg = config or StageConfig()
        self.mode = mode
        self.router = DecisionRoutingAgent()
        self.agents = {"database": DatabaseSearchAgent(), "code": CodeAnalysisAgent()}
        self.faults: dict[str, dict] = {}         # request_id -> {stage: fault}

    # ================================================================ common wrapper
    def run(self, stage: str, rid: str, record: dict) -> dict:
        """Validate input, skip bubbles, run the stage, catch everything, record the trace."""
        start = self.sup.now_ms()
        fault = self.faults.get(rid, {}).get(stage, {})
        model = INPUT_MODEL[stage]
        if model is not None:
            try:
                rec = model.model_validate(record)
            except ValidationError as exc:
                first = exc.errors()[0]
                msg = f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']}"
                rec = self._salvage(model, record, rid)
                rec.failed_stage = StageFailure(stage=stage, code="invalid_stage_input",
                                                message=f"record rejected at {stage}: {msg}"[:300])
                self._mark_failed(rid)
                self.sup.record_stage(rid, stage, "failed", start, "invalid_stage_input")
                return self._forward(stage, rec, rid)
            if (rec.failed_stage or rec.rejected) and stage != "synthesize":
                self.sup.record_stage(rid, stage, "skipped", start,
                                      "bubble: " + (rec.failed_stage.code if rec.failed_stage
                                                    else "rejected upstream"))
                return self._forward(stage, rec, rid)
        else:
            rec = record
        try:
            if fault.get("delay_ms"):
                time.sleep(fault["delay_ms"] / 1000)
            if self.cfg.stage_ms.get(stage) and stage != "process":
                time.sleep(self.cfg.stage_ms[stage] / 1000)       # simulated service time
            if fault.get("raise"):
                raise RuntimeError(f"injected fault in {stage}")
            out, note = getattr(self, "_" + stage)(rid, rec)
            # a rejection (S1 invalid input, S2 unsupported/ambiguous) is a normal decision: "done"
            status = "failed" if (out.get("failed_stage") and not out.get("rejected")
                                  and stage != "synthesize") else "done"
        except PipelineViolation as v:
            out = self._fail(stage, rec, rid, v.code, v.message)
            status, note = "failed", v.code
        except Exception as exc:      # stage boundary: type only, no stack trace or secret
            out = self._fail(stage, rec, rid, "stage_failure",
                             f"{stage} stage failed ({type(exc).__name__}: {str(exc)[:80]})")
            status, note = "failed", "stage_failure"
        if fault.get("corrupt") and stage != "synthesize":
            out = {**out, "seq": -1}                  # break the contract on purpose
            note = (note + " corrupted-output").strip()
        self.sup.record_stage(rid, stage, status, start, note)
        return out

    def _salvage(self, model, record: dict, rid: str):
        """Build a minimal valid record so the failure can still flow to S5."""
        st = self.sup.requests[rid]
        keep = {k: record.get(k) for k in ("caller", "text", "request_preview", "decision")
                if isinstance(record, dict) and record.get(k) is not None}
        try:   # keep whatever still validates (identity comes from the supervisor, not the record)
            return ProcessRecord.model_validate({**keep, "request_id": rid, "seq": st.seq})
        except ValidationError:
            return ProcessRecord(request_id=rid, seq=st.seq)

    def _forward(self, stage: str, rec, rid: str) -> dict:
        nxt = {"classify": ClassifyRecord, "dispatch": DispatchRecord,
               "process": ProcessRecord, "synthesize": ProcessRecord}[stage]
        if stage == "synthesize":
            out, _ = self._synthesize(rid, rec)
            return out
        return nxt(**rec.model_dump()).model_dump(mode="json")

    def _fail(self, stage, rec, rid, code, message) -> dict:
        if stage == "synthesize":       # last resort: still produce one final response
            base = rec if isinstance(rec, ProcessRecord) else ProcessRecord(
                request_id=rid, seq=self.sup.requests[rid].seq)
            base.failed_stage = StageFailure(stage=stage, code=code, message=message[:300])
            return self._emergency_response(rid, base)
        data = rec.model_dump() if hasattr(rec, "model_dump") else {
            "request_id": rid, "seq": self.sup.requests[rid].seq}
        data["failed_stage"] = {"stage": stage, "code": code, "message": message[:300]}
        self._mark_failed(rid)
        nxt = {"intake": IntakeRecord, "classify": ClassifyRecord, "dispatch": DispatchRecord,
               "process": ProcessRecord}[stage]
        return nxt(**data).model_dump(mode="json")

    def _mark_failed(self, rid: str) -> None:
        if "failed" in self._allowed(rid):
            self.sup.transition(rid, "failed")

    def _allowed(self, rid):
        from korra_pipeline.supervisor import ALLOWED
        return ALLOWED[self.sup.status(rid)]

    # ================================================================ S1 intake
    def _intake(self, rid: str, raw: dict):
        st = self.sup.requests[rid]
        ctx_raw = raw.get("context") or {}
        text = raw.get("text")
        try:
            ctx = build_context(**{k: v for k, v in ctx_raw.items()
                                   if k in ("user_name", "user_role", "user_email")})
            clean = clean_user_request(text)
        except PromptError as exc:
            self.sup.transition(rid, "rejected")
            rec = IntakeRecord(request_id=rid, seq=st.seq, rejected=True,
                               request_preview=preview(text or ""),
                               failed_stage=StageFailure(stage="intake", code=exc.code,
                                                         message="; ".join(exc.problems)[:300]))
            return rec.model_dump(mode="json"), f"rejected: {exc.code}"
        caller = {"user_name": ctx.user_name, "user_role": ctx.user_role,
                  "user_email": ctx.user_email}
        rec = IntakeRecord(request_id=rid, seq=st.seq, caller=caller, text=clean,
                           request_preview=preview(clean))
        self.sup.transition(rid, "validated")
        return rec.model_dump(mode="json"), "validated"

    # ================================================================ S2 classify
    def _classify(self, rid: str, rec: IntakeRecord):
        req = AgentRequest(request_id=rid, step=0, path="decision", operation="route",
                           params={"text": rec.text}, caller=rec.caller)
        res = self.router.handle(req)
        out = ClassifyRecord(**rec.model_dump())
        if res.status != "success":
            out.failed_stage = StageFailure(stage="classify", code=res.error.code,
                                            message=res.error.message)
            self.sup.transition(rid, "failed")
            return out.model_dump(mode="json"), "router error"
        out.decision = RouteDecision.model_validate(res.data["decision"])
        route = out.decision.route
        if route in ("unsupported", "ambiguous") or not out.decision.plan:
            out.rejected = True
            self.sup.transition(rid, "rejected")
            return out.model_dump(mode="json"), f"{route} ({out.decision.rule})"
        self.sup.transition(rid, "classified")
        return out.model_dump(mode="json"), f"{route} ({out.decision.rule})"

    # ================================================================ S3 dispatch
    def _dispatch(self, rid: str, rec: ClassifyRecord):
        items = []
        for i, step in enumerate(rec.decision.plan):
            wid = f"{rid}/S4/w{i}"
            self.sup.issue(wid)                       # once-only: a re-dispatch raises
            dep = step.depends_on
            items.append(WorkItem(
                work_item_id=wid,
                agent_request=AgentRequest(request_id=rid, step=i, path=step.path,
                                           operation=step.operation, params=step.params,
                                           depends_on=dep, caller=rec.caller),
                resources=resources_for(step.path, step.operation, step.params),
                depends_on_item=f"{rid}/S4/w{dep}" if dep is not None else None))
        out = DispatchRecord(**rec.model_dump(), work_items=items)
        self.sup.transition(rid, "dispatched")
        return out.model_dump(mode="json"), f"{len(items)} work item(s)"

    # ================================================================ S4 process
    def _process(self, rid: str, rec: DispatchRecord):
        out = ProcessRecord(**rec.model_dump())
        results: dict[int, AgentResult] = {}           # write-once slots, keyed by step
        work_ms = self.cfg.stage_ms.get("process", 0)
        for item in rec.work_items:
            req = item.agent_request
            if item.depends_on_item is not None:       # data dependency inside the request
                prior = results.get(req.depends_on)
                if prior is None or prior.status != "success":
                    results[req.step] = AgentResult(
                        request_id=rid, step=req.step, path=req.path,
                        operation=req.operation, status="error",
                        error={"code": "dependency_failed",
                               "message": f"step {req.depends_on} did not succeed, so step "
                                          f"{req.step} was not run"})
                    self.sup.start_item(item.work_item_id)
                    self.sup.finish_item(item.work_item_id)
                    continue
                params = dict(req.params)
                params.update({k: prior.data.get(k, []) for k in ("course_codes", "emails")})
                req = req.model_copy(update={"params": params})
            self.sup.start_item(item.work_item_id)
            res, waits, err = self._run_item(item, req, work_ms)
            out.resource_waits.extend(waits)
            if err is not None:                        # timed out: stage is incomplete
                out.failed_stage = err
                break
            self.sup.finish_item(item.work_item_id)
            if res.step in results:                    # defensive: slot is write-once
                raise PipelineViolation("duplicate_completion",
                                        f"step {res.step} of {rid} written twice")
            results[res.step] = res
        out.results = [results[k] for k in sorted(results)]
        if out.failed_stage is None:
            self.sup.transition(rid, "processed")
        else:
            self.sup.transition(rid, "failed")
        waits_note = ", ".join(f"waited {w.waited_ms:.0f} ms for {w.resource}"
                               for w in out.resource_waits)
        return out.model_dump(mode="json"), waits_note or "no resource conflict"

    def _run_item(self, item: WorkItem, req: AgentRequest, work_ms: float):
        """Claim the item's resources, run the agent; give up after item_timeout_s."""
        box: dict = {}
        agent = self.agents[req.path]

        def worker():
            try:
                with self.res.claim(item.resources, req.request_id, item.work_item_id) as waits:
                    box["waits"] = waits
                    if work_ms:
                        time.sleep(work_ms / 1000)     # simulated service time, resource held
                    if box.get("cancelled"):
                        return
                    box["result"] = agent.handle(req)
            except ResourceTimeout as t:
                box["timeout"] = f"waited {t.waited_ms:.0f} ms for {t.resource}"

        th = threading.Thread(target=worker, daemon=True, name=item.work_item_id)
        th.start()
        th.join(self.cfg.item_timeout_s)
        if th.is_alive() or "timeout" in box:
            box["cancelled"] = True                    # a late result is never written
            why = box.get("timeout") or f"no result after {self.cfg.item_timeout_s:.1f} s"
            return None, box.get("waits", []), StageFailure(
                stage="process", code="stage_timeout",
                message=f"work item {item.work_item_id} incomplete: {why}")
        return box["result"], box.get("waits", []), None

    # ================================================================ S5 synthesize
    def _synthesize(self, rid: str, rec: ProcessRecord):
        st = self.sup.requests[rid]
        d = rec.decision
        results = list(rec.results)                    # already in plan-step order
        fs = rec.failed_stage
        routing = {}
        if d is not None:
            routing = {"rule": d.rule, "scores": d.scores, "operands": d.operands,
                       "plan": [f"{i}:{s.path}.{s.operation}"
                                + (f"<-{s.depends_on}" if s.depends_on is not None else "")
                                for i, s in enumerate(d.plan)]}
        route = d.route if d is not None else "unsupported"
        if fs is not None and fs.stage == "intake":    # Project 12 validation failed
            status, code = "error", fs.code
            answer = "The request could not be processed: " + fs.message
            routing = {"rule": "V0 input_validation"}
        elif fs is not None and fs.code == "stage_timeout":
            status, code = "incomplete", "stage_timeout"
            done = "; ".join(f"step {r.step} {r.path}.{r.operation}={r.status}" for r in results)
            answer = (f"Only part of the request finished: {fs.message}. "
                      f"Completed: {done or 'nothing'}.")
        elif fs is not None:
            status, code = "error", fs.code
            answer = f"The request failed in the {fs.stage} stage ({fs.code}): {fs.message}"
        else:
            status, answer, code = compose_answer(d.model_dump(mode="json"), results)
        flags = ["injection_pattern_detected"] if guards.flag_injection(rec.text) else []
        trace = PipelineTrace(request_status="completed", status_history=st.history + ["completed"],
                              stages=st.events, resource_waits=rec.resource_waits,
                              failed_stage=fs, mode=self.mode)
        resp = PipelineResponse(
            request_id=rid, seq=st.seq, route=route, status=status,
            answer=guards.redact(answer)[:3000], reason_code=code,
            paths_used=(["decision"] if d is not None else []) + [r.path for r in results],
            results=results, routing=routing, guard_flags=flags, pipeline=trace)
        if fs is None and status != "incomplete":       # P14 response contract still holds
            MultiPathResponse(**resp.model_dump(exclude={"seq", "pipeline"}))
        if self.cfg.log_routes:
            with self.res.claim(["routing_log"], rid, f"{rid}/S5"):
                self._log(resp, rec)
        return resp.model_dump(mode="json"), status

    def _emergency_response(self, rid, rec: ProcessRecord) -> dict:
        st = self.sup.requests[rid]
        trace = PipelineTrace(request_status="completed",
                              status_history=st.history + ["completed"], stages=st.events,
                              failed_stage=rec.failed_stage, mode=self.mode)
        return PipelineResponse(request_id=rid, seq=st.seq, route="unsupported", status="error",
                                answer=f"The request failed in the synthesize stage: "
                                       f"{rec.failed_stage.message}",
                                reason_code=rec.failed_stage.code,
                                pipeline=trace).model_dump(mode="json")

    def _log(self, resp: PipelineResponse, rec: ProcessRecord) -> None:
        entry = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "request_id": resp.request_id, "seq": resp.seq, "mode": self.mode,
                 "role": rec.caller.user_role if rec.caller else None,
                 "request": rec.request_preview, "route": resp.route,
                 "rule": resp.routing.get("rule"), "plan": resp.routing.get("plan"),
                 "steps": [f"{r.path}.{r.operation}={r.status}" for r in resp.results],
                 "status": resp.status, "reason_code": resp.reason_code,
                 "status_history": resp.pipeline.status_history,
                 "resource_waits": [f"{w.resource}:{w.waited_ms}ms" for w in rec.resource_waits]}
        line = guards.redact(json.dumps(entry, default=str))
        try:
            ROUTING_LOG.parent.mkdir(parents=True, exist_ok=True)
            with ROUTING_LOG.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
