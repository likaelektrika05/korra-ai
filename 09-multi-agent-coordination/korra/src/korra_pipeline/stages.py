"""
Filename: stages.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15, extended in Project 16 (hazards)

The five pipeline stages. Each stage is one function with the same shape:

    stage(record_in: dict) -> record_out: dict

  1. validate the incoming record against the previous stage's contract
     (a bad record -> failed_stage = invalid_stage_input, never an exception)
  2. P16 CONTROL CHECK (S2..S5 entry): is the record's path_epoch still the
     request's epoch, and is the request not cancelled? If not, the stale path
     is flushed and the request is rerouted (or ends "cancelled") BEFORE this
     stage does any work on the old path.
  3. if the record already failed or was rejected upstream, pass it on
     unchanged (a bubble: the stage does no work, its trace row says "skipped")
  4. do this stage's one job, update the supervisor's RequestStatus
  5. return the next contract's record

    S1 intake      Project 12 RuntimeContext + clean_user_request (reused, not copied)
    S2 classify    Project 14 Decision/Routing agent -> RouteDecision
                   P16: transient router failure -> retried (control hazard decision_failed);
                        ambiguous -> route_unresolved, nothing is issued on a guess
    S3 dispatch    supervisor issues one WorkItem per plan step (once-only ledger)
                   and states which shared resources each item will claim
    S4 process     P16: MULTI-ISSUE. Every work item of the request is issued at once
                   and passes the hazard checks in priority order:
                     control    stale path / cancelled -> squash (never runs)
                     data       producer not ready -> stall on the scoreboard, then
                                FORWARD the producer's value (or wait for commit
                                when forwarding is off); producer failed -> squash consumer
                     structural resource at capacity -> stall, oldest request first
                   and is checked again after it finishes (a result from a path that
                   changed meanwhile is discarded, never committed)
    S5 synthesize  the ONLY stage that writes a final response. P16: stale-path
                   guard (drops any result whose work item epoch is not current) and
                   the commit point (amend/cancel refused from here on)

Fault injection (tests and demo only; never reachable from user text):
`faults = {"<stage>": {"raise": true} | {"delay_ms": N} | {"corrupt": true},
           "classify": {"fail_times": N},                      # P16 transient router failure
           "process": {"inject_stale": true},                  # P16 a stale result sneaks in
           "items": {"w0": {"hold_ms": N, "gate": "<signal>",    # P16 hold a resource
                            "pre_ms": N}}}`                      #     ask for it N ms late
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
from korra_pipeline.contracts import (STAGES, ClassifyRecord, DispatchRecord, IntakeRecord,
                                      PipelineResponse, PipelineTrace, ProcessRecord,
                                      StageFailure, WorkItem)
from korra_pipeline.hazards import HazardUnit, _epoch_of
from korra_pipeline.resources import ClaimAborted, ResourceManager, ResourceTimeout
from korra_pipeline.supervisor import ALLOWED, PipelineViolation, Supervisor
from korra_react import guards
from korra_react.prompts import PromptError, build_context, clean_user_request

ROUTING_LOG = Path(os.getenv("ROUTING_LOG", "evidence/routing_log.jsonl"))
INPUT_MODEL = {"intake": None, "classify": IntakeRecord, "dispatch": ClassifyRecord,
               "process": DispatchRecord, "synthesize": ProcessRecord}
CANCELLED_TEXT = ("The request was cancelled before it finished. Its in-flight work was "
                  "stopped and no partial result was kept.")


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


def _stage_epoch(stage_instance: str) -> int:
    """'<rid>/S2' -> 0, '<rid>/e1.S2' -> 1"""
    tag = stage_instance.rsplit("/", 1)[-1]
    return int(tag[1:].split(".")[0]) if tag.startswith("e") else 0


def item_id(rid: str, epoch: int, step: int) -> str:
    """Epoch 0 keeps the Project 15 id; later paths get their own ids (never reused)."""
    return f"{rid}/S4/w{step}" if epoch == 0 else f"{rid}/S4/e{epoch}.w{step}"


class StageConfig:
    def __init__(self, stage_ms: dict | None = None, item_timeout_s: float = 10.0,
                 log_routes: bool = True, forwarding: bool = True, writeback_ms: float = 0.0,
                 multi_issue: bool = True, decision_retries: int = 1,
                 retry_backoff_ms: float = 20.0):
        # stage_ms: SIMULATED service time per stage (ms), e.g. to stand in for a model
        # call. 0 by default; the throughput demo sets it so stage times are comparable.
        self.stage_ms = {s: 0 for s in STAGES}
        self.stage_ms.update(stage_ms or {})
        self.item_timeout_s = item_timeout_s
        self.log_routes = log_routes
        # ---- Project 16 hazard policy
        self.forwarding = forwarding          # data: bypass producer value to the consumer
        self.writeback_ms = writeback_ms      # SIMULATED time to commit a result (validate,
                                              # redact, store); forwarding skips this wait
        self.multi_issue = multi_issue        # S4 issues all items of a request at once
        self.decision_retries = decision_retries
        self.retry_backoff_ms = retry_backoff_ms


class Stages:
    def __init__(self, supervisor: Supervisor, resources: ResourceManager,
                 config: StageConfig | None = None, mode: str = "sequential",
                 hazards: HazardUnit | None = None):
        self.sup, self.res = supervisor, resources
        self.cfg = config or StageConfig()
        self.mode = mode
        self.hu = hazards or resources.hazards or HazardUnit(supervisor.now_ms)
        if resources.hazards is None:
            resources.hazards = self.hu
        supervisor.hazards = self.hu
        self.router = DecisionRoutingAgent()
        self.agents = {"database": DatabaseSearchAgent(), "code": CodeAnalysisAgent()}
        self.faults: dict[str, dict] = {}         # request_id -> {stage: fault}
        self._decision_attempts: dict[str, int] = {}

    # ================================================================ common wrapper
    def run(self, stage: str, rid: str, record: dict) -> dict:
        """Validate input, control check, skip bubbles, run the stage, catch everything."""
        start = self.sup.now_ms()
        self.hu.signal(f"stage:{stage}:{rid}")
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
                self.sup.record_stage(rid, stage, "failed", start, "invalid_stage_input",
                                      epoch=rec.path_epoch)
                return self._forward(stage, rec, rid)
            # ---- P16 control check: priority 1, before any work on this record's path
            rec, cnote = self.control_check(stage, rid, rec)
            if cnote and stage != "synthesize":
                start = self.sup.now_ms()          # replayed stages were recorded meanwhile
            if (rec.failed_stage or rec.rejected) and stage != "synthesize":
                self.sup.record_stage(rid, stage, "skipped", start,
                                      "bubble: " + (rec.failed_stage.code if rec.failed_stage
                                                    else "rejected upstream")
                                      + (f" ({cnote})" if cnote else ""), epoch=rec.path_epoch)
                return self._forward(stage, rec, rid)
        else:
            rec = record
        self.hu.signal(f"working:{stage}:{rid}")      # P16: the stage is now in service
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
                                  and stage != "synthesize"
                                  and out["failed_stage"]["code"] != "cancelled") else "done"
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
        ep = out.get("path_epoch", (out.get("pipeline") or {}).get("path_epoch", 0)) \
            if isinstance(out, dict) else 0
        self.sup.record_stage(rid, stage, status, start, note, epoch=ep if ep is not None and ep >= 0 else 0)
        return out

    def _salvage(self, model, record: dict, rid: str):
        """Build a minimal valid record so the failure can still flow to S5."""
        st = self.sup.requests[rid]
        keep = {k: record.get(k) for k in ("caller", "text", "request_preview", "decision")
                if isinstance(record, dict) and record.get(k) is not None}
        try:   # keep whatever still validates (identity comes from the supervisor, not the record)
            return ProcessRecord.model_validate({**keep, "request_id": rid, "seq": st.seq,
                                                 "path_epoch": st.epoch})
        except ValidationError:
            return ProcessRecord(request_id=rid, seq=st.seq, path_epoch=st.epoch)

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
        return ALLOWED[self.sup.status(rid)]

    # ================================================================ P16 control hazards
    def control_check(self, stage: str, rid: str, rec):
        """Detect a control hazard on this record BEFORE the stage works on it.
        Returns (record to continue with, note or "")."""
        fs = rec.failed_stage
        if fs is not None and fs.code == "cancelled":
            return rec, ""
        if self.sup.is_cancelled(rid):
            return self._cancel(stage, rid, rec), "cancelled"
        cur = self.sup.epoch(rid)
        if rec.path_epoch == cur:
            return rec, ""
        # the caller amended the request: this record carries an OLD path
        if (fs is not None and fs.stage == "intake") or "redirected" not in self._allowed(rid):
            # nothing can be rerouted (invalid caller, or the request already failed):
            # adopt the new epoch so the old failure is reported once, for the current path
            ev = self.hu.detect("control", "route_changed", rid, stage, epoch=rec.path_epoch,
                                other=f"epoch {rec.path_epoch} -> {cur}",
                                note="amend arrived after the request had already failed")
            self.hu.resolve(ev, "discard", note="amendment ignored; failure stands")
            rec.path_epoch = cur
            return rec, "amend ignored"
        return self._redirect(stage, rid, rec, cur), "redirected"

    def _flush(self, rid: str, rec, epoch: int) -> tuple[list[str], float]:
        """Squash every issued-but-unfinished item of the old path; count wasted work
        (agent time of results that will never be used + of discarded stale results)."""
        for it in getattr(rec, "work_items", []) or []:
            self.sup.squash_item(it.work_item_id)
            self.hu.kill_producer(it.work_item_id)
        self.hu.clear_request(rid, epoch)
        squashed = sorted(w for w in self.sup.ledger()[2]
                          if w.startswith(rid + "/") and _epoch_of(w) == epoch)
        # wasted work = stage time already spent on the old path (S2..S5; S1's checks stay
        # valid) + time of items that were running when the path changed
        wasted = sum(e.end_ms - e.start_ms for e in self.sup.requests[rid].events
                     if e.stage != "intake" and _stage_epoch(e.stage_instance) == epoch)
        wasted += sum(e.cost_ms for e in self.hu.for_request(rid)
                      if e.kind == "stale_result" and e.epoch == epoch)
        if isinstance(rec, ProcessRecord) and not any(
                e.stage == "process" and _stage_epoch(e.stage_instance) == epoch
                for e in self.sup.requests[rid].events):
            wasted += sum(r.elapsed_ms for r in rec.results)   # S4 still in progress
        return squashed, round(wasted, 2)

    def _cancel(self, stage: str, rid: str, rec):
        ev = self.hu.detect("control", "request_cancelled", rid, stage, epoch=rec.path_epoch,
                            note=f"cancel seen in {stage}")
        squashed, wasted = self._flush(rid, rec, rec.path_epoch)
        self.hu.resolve(ev, "flush_cancel", cost_ms=wasted,
                        note=f"squashed {squashed or 'nothing'}; "
                             f"{len(getattr(rec, 'results', []) or [])} committed result(s) dropped")
        if "cancelled" in self._allowed(rid):
            self.sup.transition(rid, "cancelled")
        data = rec.model_dump()
        data["failed_stage"] = {"stage": stage, "code": "cancelled",
                                "message": f"cancelled by the caller (seen at {stage})"}
        if "results" in data:
            data["results"], data["result_items"] = [], []
        return type(rec).model_validate(data)

    def _redirect(self, stage: str, rid: str, rec, new_epoch: int):
        """FLUSH the old path, then REROUTE: classify the amended text again and replay
        the stages up to (not including) `stage`. The replay runs in this stage's slot
        (like a refetch that holds the slot): sending the record backwards through the
        bounded queues could deadlock against requests flowing forward."""
        old = rec.path_epoch
        issued = bool(getattr(rec, "work_items", None))
        ev = self.hu.detect("control", "route_changed", rid, stage, epoch=old,
                            other=f"epoch {old} -> {new_epoch}",
                            note=f"amended in flight; old route "
                                 f"{rec.decision.route if getattr(rec, 'decision', None) else 'not decided'}")
        squashed, wasted = self._flush(rid, rec, old)
        self.sup.transition(rid, "redirected")
        text = self.sup.text_for(rid, new_epoch)
        try:
            clean = clean_user_request(text)
            new = IntakeRecord(request_id=rid, seq=rec.seq, caller=rec.caller, text=clean,
                               request_preview=preview(clean), path_epoch=new_epoch)
        except PromptError as exc:
            new = IntakeRecord(request_id=rid, seq=rec.seq, caller=rec.caller, rejected=True,
                               request_preview=preview(text or ""), path_epoch=new_epoch,
                               failed_stage=StageFailure(stage="classify", code=exc.code,
                                                         message="; ".join(exc.problems)[:300]))
            self.sup.transition(rid, "rejected")
        self.hu.resolve(ev, "flush_reroute" if issued or stage in ("process", "synthesize")
                        else "reroute", cost_ms=wasted,
                        note=f"squashed {squashed or 'nothing'}; replay from S2 for epoch {new_epoch}")
        out = new.model_dump(mode="json")
        for s in STAGES[1:STAGES.index(stage)]:        # classify .. stage before this one
            out = self.run(s, rid, out)
        return INPUT_MODEL[stage].model_validate(out)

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
                               request_preview=preview(text or ""), path_epoch=st.epoch,
                               failed_stage=StageFailure(stage="intake", code=exc.code,
                                                         message="; ".join(exc.problems)[:300]))
            return rec.model_dump(mode="json"), f"rejected: {exc.code}"
        caller = {"user_name": ctx.user_name, "user_role": ctx.user_role,
                  "user_email": ctx.user_email}
        self.sup.set_text(rid, 0, clean)
        rec = IntakeRecord(request_id=rid, seq=st.seq, caller=caller, text=clean,
                           request_preview=preview(clean))
        self.sup.transition(rid, "validated")
        return rec.model_dump(mode="json"), "validated"

    # ================================================================ S2 classify
    def _route_once(self, rid: str, req: AgentRequest):
        n = self._decision_attempts.get(rid, 0) + 1
        self._decision_attempts[rid] = n
        fail_times = self.faults.get(rid, {}).get("classify", {}).get("fail_times", 0)
        if n <= fail_times:
            raise TimeoutError(f"injected transient router failure (attempt {n})")
        return self.router.handle(req)

    def _classify(self, rid: str, rec: IntakeRecord):
        req = AgentRequest(request_id=rid, step=0, path="decision", operation="route",
                           params={"text": rec.text}, caller=rec.caller)
        out = ClassifyRecord(**rec.model_dump())
        ev, res, last = None, None, None
        for attempt in range(1 + self.cfg.decision_retries):
            try:
                res = self._route_once(rid, req)
                break
            except Exception as exc:                   # transient: the path is unresolved
                last = f"{type(exc).__name__}: {str(exc)[:80]}"
                if ev is None:
                    ev = self.hu.detect("control", "decision_failed", rid, "classify",
                                        epoch=rec.path_epoch, note=last)
                if attempt < self.cfg.decision_retries:
                    self.hu.retries += 1
                    time.sleep(self.cfg.retry_backoff_ms / 1000)
        if res is None:                                # retries used up: controlled failure
            self.hu.resolve(ev, "retry_exhausted",
                            note=f"{1 + self.cfg.decision_retries} attempt(s); nothing dispatched")
            out.failed_stage = StageFailure(stage="classify", code="decision_failed",
                                            message=f"routing failed after "
                                                    f"{1 + self.cfg.decision_retries} attempt(s): "
                                                    f"{last}"[:300])
            self.sup.transition(rid, "failed")
            return out.model_dump(mode="json"), "decision_failed (retries exhausted)"
        if ev is not None:
            self.hu.resolve(ev, "retry", note=f"succeeded on attempt "
                                              f"{self._decision_attempts[rid]}")
        if res.status != "success":
            out.failed_stage = StageFailure(stage="classify", code=res.error.code,
                                            message=res.error.message)
            self.sup.transition(rid, "failed")
            return out.model_dump(mode="json"), "router error"
        out.decision = RouteDecision.model_validate(res.data["decision"])
        route = out.decision.route
        if route in ("unsupported", "ambiguous") or not out.decision.plan:
            if route == "ambiguous":                   # control hazard: no valid path yet
                u = self.hu.detect("control", "route_unresolved", rid, "classify",
                                   epoch=rec.path_epoch, other=out.decision.rule,
                                   note="operand missing; branch target unknown")
                self.hu.resolve(u, "no_dispatch", cost_ms=0,
                                note="bubble; clarification asked, nothing issued on a guess")
            out.rejected = True
            self.sup.transition(rid, "rejected")
            return out.model_dump(mode="json"), f"{route} ({out.decision.rule})"
        self.sup.transition(rid, "classified")
        retry_note = f", after {self._decision_attempts[rid] - 1} retry" if ev else ""
        return out.model_dump(mode="json"), f"{route} ({out.decision.rule}){retry_note}"

    # ================================================================ S3 dispatch
    def _dispatch(self, rid: str, rec: ClassifyRecord):
        items = []
        ep = rec.path_epoch
        for i, step in enumerate(rec.decision.plan):
            wid = item_id(rid, ep, i)
            self.sup.issue(wid)                       # once-only: a re-dispatch raises
            dep = step.depends_on
            items.append(WorkItem(
                work_item_id=wid,
                agent_request=AgentRequest(request_id=rid, step=i, path=step.path,
                                           operation=step.operation, params=step.params,
                                           depends_on=dep, caller=rec.caller),
                resources=resources_for(step.path, step.operation, step.params),
                depends_on_item=item_id(rid, ep, dep) if dep is not None else None))
        out = DispatchRecord(**rec.model_dump(), work_items=items)
        self.sup.transition(rid, "dispatched")
        return out.model_dump(mode="json"), f"{len(items)} work item(s)" + (
            f" (epoch {ep})" if ep else "")

    # ================================================================ S4 process
    def _process(self, rid: str, rec: DispatchRecord):
        out = ProcessRecord(**rec.model_dump())
        out.results, out.result_items = [], []
        ep = rec.path_epoch
        seq = self.sup.requests[rid].seq
        items = rec.work_items
        self.hu.register_producers(rid, ep, [it.depends_on_item for it in items
                                             if it.depends_on_item])
        shared = {"results": {}, "owners": {}, "waits": [], "timeouts": [],
                  "lock": threading.Lock(), "notes": []}
        stale = lambda: self.sup.epoch(rid) != ep or self.sup.is_cancelled(rid)   # noqa: E731
        ifaults = self.faults.get(rid, {}).get("items", {})
        if self.cfg.multi_issue:
            ths = [threading.Thread(target=self._item, daemon=True, name=it.work_item_id,
                                    args=(rid, ep, seq, it, shared, stale,
                                          ifaults.get(f"w{it.agent_request.step}", {})))
                   for it in items]
            for th in ths:
                th.start()
            for th in ths:
                th.join()
        else:
            for it in items:                           # Project 15 behaviour: one at a time
                self._item(rid, ep, seq, it, shared, stale,
                           ifaults.get(f"w{it.agent_request.step}", {}))
        out.resource_waits = list(shared["waits"])
        steps = sorted(shared["results"])
        out.results = [shared["results"][k] for k in steps]
        out.result_items = [shared["owners"][k] for k in steps]
        if self.faults.get(rid, {}).get("process", {}).get("inject_stale") and ep > 0:
            # test only: a result of the FLUSHED old path sneaks into the record
            # (as a buggy late writer would); S5's stale-path guard must drop it
            ghost = AgentResult(request_id=rid, step=len(out.results), path="database",
                                operation="list_courses", status="success",
                                data={"note": "result from the old path"})
            out.results.append(ghost)
            out.result_items.append(item_id(rid, ep - 1, 0))
        # ---- control hazard seen during S4: flush this path, then reroute or cancel
        if self.sup.is_cancelled(rid):
            return self._cancel("process", rid, out).model_dump(mode="json"), "cancelled: flushed"
        if self.sup.epoch(rid) != ep:
            new = self._redirect("process", rid, out, self.sup.epoch(rid))
            if new.failed_stage or new.rejected:
                return ProcessRecord(**new.model_dump()).model_dump(mode="json"), \
                    f"redirected -> epoch {new.path_epoch} (no work: rejected)"
            res, note = self._process(rid, new)          # new path, new item ids
            return res, f"redirected -> epoch {new.path_epoch}; {note}"
        if shared["timeouts"]:                          # timed out: stage is incomplete
            out.failed_stage = shared["timeouts"][0]
            self.sup.transition(rid, "failed")
        else:
            self.sup.transition(rid, "processed")
        notes = [f"waited {w.waited_ms:.0f} ms for {w.resource}" for w in out.resource_waits]
        notes += shared["notes"]
        return out.model_dump(mode="json"), ", ".join(notes) or "no hazard"

    def _squash(self, rid, ep, wid, why) -> None:
        self.sup.squash_item(wid)
        self.hu.kill_producer(wid)

    def _item(self, rid, ep, seq, item: WorkItem, shared, stale, ifault) -> None:
        """Issue ONE work item through the hazard checks (control > data > structural)."""
        wid, req = item.work_item_id, item.agent_request
        # ---- 1. control: never start work for a stale path
        if stale():
            self._squash(rid, ep, wid, "stale before issue")
            return
        self.sup.start_item(wid)
        t_issue = self.sup.now_ms()
        self.hu.signal(f"issued:{wid}")
        # ---- 2. data: the consumer's operands must be valid before it may claim anything
        if item.depends_on_item is not None:
            prod = item.depends_on_item
            ev = None
            if self.hu.producer_state(prod) != "committed":
                ev = self.hu.detect("data", "raw_pending_producer", rid, "process", epoch=ep,
                                    work_item=wid, other=prod,
                                    note=f"{wid} reads course_codes/emails written by {prod}")
            t0 = time.perf_counter()
            # bounded by the PRODUCER's own timeout (it is killed then), plus a backstop
            ent = self.hu.wait_producer(prod, self.cfg.forwarding,
                                        2 * self.cfg.item_timeout_s + 1, stale)
            waited = (time.perf_counter() - t0) * 1000
            if ent is None and stale():
                if ev:
                    self.hu.resolve(ev, "stall", cost_ms=waited, note="abandoned: path stale")
                self._squash(rid, ep, wid, "stale while waiting for producer")
                return
            if ent is None or not ent["ok"] or ent["result"] is None:
                why = "producer gave no result in time" if ent is None else (
                    f"producer status {ent['result'].status if ent['result'] else 'none'}")
                if ev:
                    self.hu.resolve(ev, "timeout_release" if ent is None else "stall",
                                    cost_ms=waited, note=why)
                pf = self.hu.detect("data", "producer_failed", rid, "process", epoch=ep,
                                    work_item=wid, other=prod, note=why)
                self.hu.resolve(pf, "squash_consumer", cost_ms=0,
                                note="consumer not run; no stale or empty value used")
                res = AgentResult(request_id=rid, step=req.step, path=req.path,
                                  operation=req.operation, status="error",
                                  error={"code": "dependency_failed",
                                         "message": f"step {req.depends_on} did not succeed, "
                                                    f"so step {req.step} was not run"})
                self._commit(rid, ep, wid, res, shared, stale, t_issue)
                return
            if ev:
                if not self.cfg.forwarding:
                    how = "stall_until_commit"
                elif waited > 0.5:
                    how = "stall_then_forward"
                else:
                    how = "forward"
                self.hu.resolve(ev, how, cost_ms=waited,
                                note=f"operands taken from {prod}'s "
                                     f"{'output latch (bypass)' if self.cfg.forwarding else 'committed result'}")
                shared["notes"].append(f"{wid} {how} {waited:.0f} ms")
            prior = ent["result"]
            params = dict(req.params)
            params.update({k: prior.data.get(k, []) for k in ("course_codes", "emails")})
            req = req.model_copy(update={"params": params})
        # ---- 3. structural: claim the item's resources (oldest request first)
        res, waits, err = self._run_item(item, req, self.cfg.stage_ms.get("process", 0),
                                         ifault, prio=(seq, req.step), abort=stale, epoch=ep)
        with shared["lock"]:
            shared["waits"].extend(waits)
        if err == "aborted":
            self._squash(rid, ep, wid, "stale while waiting for a resource")
            return
        if err is not None:                             # timed out
            with shared["lock"]:
                shared["timeouts"].append(err)
            self._squash(rid, ep, wid, "timed out")
            return
        self._commit(rid, ep, wid, res, shared, stale, t_issue)

    def _commit(self, rid, ep, wid, res: AgentResult, shared, stale, t_issue=None) -> None:
        """Re-check control after the work, publish (forwardable), then commit."""
        if stale():                                      # path changed while we worked
            ev = self.hu.detect("control", "stale_result", rid, "process", epoch=ep,
                                work_item=wid, note="finished after the path changed")
            self.hu.resolve(ev, "discard", cost_ms=(self.sup.now_ms() - t_issue)
                            if t_issue is not None else res.elapsed_ms,
                            note="result never committed (cost = time the item ran)")
            self._squash(rid, ep, wid, "stale result")
            return
        self.hu.publish(wid, res, res.status == "success")
        if self.cfg.writeback_ms:
            time.sleep(self.cfg.writeback_ms / 1000)     # simulated commit latency
        with shared["lock"]:
            try:
                self.sup.finish_item(wid)
            except PipelineViolation:                    # squashed meanwhile: late result refused
                return
            shared["results"][res.step] = res
            shared["owners"][res.step] = wid
        self.hu.commit(wid)
        self.hu.signal(f"committed:{wid}")

    def _run_item(self, item: WorkItem, req: AgentRequest, work_ms: float, ifault=None,
                  prio=(10 ** 9, 0), abort=None, epoch: int = 0):
        """Claim the item's resources, run the agent; give up after item_timeout_s."""
        box: dict = {}
        agent = self.agents[req.path]
        ifault = ifault or {}

        def worker():
            if ifault.get("pre_ms"):                       # test: item asks for its resources late
                time.sleep(ifault["pre_ms"] / 1000)
            try:
                with self.res.claim(item.resources, req.request_id, item.work_item_id,
                                    prio=prio, abort=abort, epoch=epoch) as waits:
                    box["waits"] = waits
                    if ifault.get("gate"):                 # test: hold until signal(s) fired
                        gates = ifault["gate"] if isinstance(ifault["gate"], list) else [ifault["gate"]]
                        for g in gates:
                            self.hu.wait_signal(g, ifault.get("gate_timeout_s", 5.0))
                    if ifault.get("hold_ms"):
                        time.sleep(ifault["hold_ms"] / 1000)
                    if work_ms:
                        time.sleep(work_ms / 1000)     # simulated service time, resource held
                    if box.get("cancelled"):
                        return
                    box["result"] = agent.handle(req)
            except ResourceTimeout as t:
                box["timeout"] = f"waited {t.waited_ms:.0f} ms for {t.resource}"
            except ClaimAborted:
                box["aborted"] = True

        th = threading.Thread(target=worker, daemon=True, name=item.work_item_id)
        th.start()
        th.join(self.cfg.item_timeout_s)
        if box.get("aborted"):
            return None, box.get("waits", []), "aborted"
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
        # ---- commit point: the path must still be current at the moment S5 commits
        while True:
            cancelled = rec.failed_stage is not None and rec.failed_stage.code == "cancelled"
            if cancelled:
                with self.sup._lock:
                    st.committing = True
                break
            if self.sup.begin_commit(rid, rec.path_epoch):
                break
            rec, _ = self.control_check("synthesize", rid, rec)
            rec = ProcessRecord.model_validate(rec.model_dump())
        # ---- stale-path guard: only results of the current path may reach the answer
        keep, used = [], []
        items = rec.result_items or [None] * len(rec.results)
        for r, wid in zip(rec.results, items):
            if wid is not None and (_epoch_of(wid) != rec.path_epoch or self.sup.is_squashed(wid)):
                ev = self.hu.detect("control", "stale_result", rid, "synthesize",
                                    epoch=_epoch_of(wid), work_item=wid,
                                    note=f"result of epoch {_epoch_of(wid)} reached S5; "
                                         f"current epoch {rec.path_epoch}")
                self.hu.resolve(ev, "discard", cost_ms=r.elapsed_ms,
                                note="dropped before synthesis")
                continue
            keep.append(r)
            if wid:
                used.append(wid)
        self.sup.result_owner[rid] = used
        d = rec.decision
        results = keep                                  # already in plan-step order
        fs = rec.failed_stage
        routing = {}
        if d is not None:
            routing = {"rule": d.rule, "scores": d.scores, "operands": d.operands,
                       "plan": [f"{i}:{s.path}.{s.operation}"
                                + (f"<-{s.depends_on}" if s.depends_on is not None else "")
                                for i, s in enumerate(d.plan)]}
        route = d.route if d is not None else "unsupported"
        if fs is not None and fs.code == "cancelled":
            status, code, answer, results = "cancelled", "cancelled", CANCELLED_TEXT, []
        elif fs is not None and fs.stage == "intake":    # Project 12 validation failed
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
        squashed = sorted(w for w in self.sup.ledger()[2] if w.startswith(rid + "/"))
        trace = PipelineTrace(request_status="completed", status_history=st.history + ["completed"],
                              stages=st.events, resource_waits=rec.resource_waits,
                              failed_stage=fs, mode=self.mode, path_epoch=rec.path_epoch,
                              hazards=self.hu.for_request(rid), squashed_items=squashed)
        resp = PipelineResponse(
            request_id=rid, seq=st.seq, route=route, status=status,
            answer=guards.redact(answer)[:3000], reason_code=code,
            paths_used=(["decision"] if d is not None else []) + [r.path for r in results],
            results=results, routing=routing, guard_flags=flags, pipeline=trace)
        if fs is None and status not in ("incomplete", "cancelled"):
            MultiPathResponse(**resp.model_dump(exclude={"seq", "pipeline"}))  # P14 contract
        if self.cfg.log_routes:
            with self.res.claim(["routing_log"], rid, f"{rid}/S5", prio=(st.seq, 99),
                                stage="synthesize"):
                self._log(resp, rec)
        return resp.model_dump(mode="json"), status + (f" (epoch {rec.path_epoch})"
                                                        if rec.path_epoch else "")

    def _emergency_response(self, rid, rec: ProcessRecord) -> dict:
        st = self.sup.requests[rid]
        with self.sup._lock:
            st.committing = True
        trace = PipelineTrace(request_status="completed",
                              status_history=st.history + ["completed"], stages=st.events,
                              failed_stage=rec.failed_stage, mode=self.mode,
                              path_epoch=rec.path_epoch, hazards=self.hu.for_request(rid))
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
                 "path_epoch": resp.pipeline.path_epoch,
                 "hazards": [f"{h.hazard_class}:{h.kind}->{h.resolution}"
                             for h in resp.pipeline.hazards],
                 "resource_waits": [f"{w.resource}:{w.waited_ms}ms" for w in rec.resource_waits]}
        line = guards.redact(json.dumps(entry, default=str))
        try:
            ROUTING_LOG.parent.mkdir(parents=True, exist_ok=True)
            with ROUTING_LOG.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
