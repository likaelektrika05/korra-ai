r"""
Filename: graph.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

Multi-path Korra (LangGraph). Shared state flows through one graph; each
specialized path is a separate node that only reads its own AgentRequest and
appends one AgentResult.

    START -> decide --(route)--> database_path --+
                |                code_path ------+--(next step? pc < len(plan))--> next path
                |                                +--(plan done)--> assemble -> END
                +--(unsupported / ambiguous / invalid)--> reject -> assemble -> END

    decide          Decision/Routing agent: decodes the request into a RouteDecision
                    (route, rule, operands, plan). This is the "control unit".
    database_path   Database Search agent executes plan[pc]   ("memory-reference path")
    code_path       Code Analysis agent executes plan[pc]     ("arithmetic-logical path")
    select_next     after every path node: pc indexes the next plan step, like a
                    program counter selecting the next datapath; the combined route
                    therefore runs code_path then database_path (C1) or database_path
                    then code_path (C2). Steps run one at a time on purpose:
                    staged pipelining and concurrency belong to Projects 15-17.
    reject          unsupported / ambiguous requests stop with a reason code, no path runs
    assemble        builds the single MultiPathResponse (same shape on every route)

SHARED state (MultiPathState) is owned by the graph: request_id, caller,
text, decision, pc, results. Agents never see or modify it directly; they get
an immutable AgentRequest and return a new AgentResult, which the graph appends.
"""

from __future__ import annotations

import operator
from typing import Annotated, Any

from typing_extensions import TypedDict

from langgraph.graph import END, START, StateGraph

from korra_multipath.code_agent import CodeAnalysisAgent
from korra_multipath.contracts import AgentRequest, AgentResult, CallerContext, MultiPathResponse
from korra_multipath.db_agent import DatabaseSearchAgent
from korra_multipath.formatting import compose_answer
from korra_multipath.router import DecisionRoutingAgent

DB_AGENT, CODE_AGENT, ROUTER = DatabaseSearchAgent(), CodeAnalysisAgent(), DecisionRoutingAgent()


class MultiPathState(TypedDict):
    request_id: str
    caller: dict
    text: str
    decision: dict | None
    decision_result: dict | None
    pc: int                                            # index of the next plan step
    results: Annotated[list[dict], operator.add]       # append-only: one per executed step
    response: dict | None


# ---------------------------------------------------------------- nodes
def decide(state: MultiPathState) -> dict:
    req = AgentRequest(request_id=state["request_id"], step=0, path="decision",
                       operation="route", params={"text": state["text"]},
                       caller=CallerContext(**state["caller"]))
    res = ROUTER.handle(req)
    return {"decision": res.data.get("decision"), "decision_result": res.model_dump(mode="json"),
            "pc": 0}


def _run_step(state: MultiPathState, agent) -> dict:
    plan = state["decision"]["plan"]
    pc = state["pc"]
    step = plan[pc]
    params = dict(step["params"])
    dep = step.get("depends_on")
    if dep is not None:                       # dependent step: input = earlier step's output
        prior = next((r for r in state["results"] if r["step"] == dep), None)
        if prior is None or prior["status"] != "success":
            failed = AgentResult(request_id=state["request_id"], step=pc,
                                 path=step["path"], operation=step["operation"], status="error",
                                 error={"code": "dependency_failed",
                                        "message": f"step {dep} did not succeed, so step {pc} "
                                                   "was not run"})
            return {"results": [failed.model_dump(mode="json")], "pc": pc + 1}
        params.update({k: prior["data"].get(k, []) for k in ("course_codes", "emails")})
    req = AgentRequest(request_id=state["request_id"], step=pc, path=step["path"],
                       operation=step["operation"], params=params, depends_on=dep,
                       caller=CallerContext(**state["caller"]))
    return {"results": [agent.handle(req).model_dump(mode="json")], "pc": pc + 1}


def database_path(state: MultiPathState) -> dict:
    return _run_step(state, DB_AGENT)


def code_path(state: MultiPathState) -> dict:
    return _run_step(state, CODE_AGENT)


def reject(state: MultiPathState) -> dict:
    return {}


def assemble(state: MultiPathState) -> dict:
    d = state["decision"]
    if d is None:   # the router itself returned an error result
        err = (state["decision_result"] or {}).get("error") or {}
        resp = MultiPathResponse(request_id=state["request_id"], route="unsupported",
                                 status="error", reason_code=err.get("code", "invalid_input"),
                                 answer="The request could not be routed: "
                                        + err.get("message", "unknown error"))
        return {"response": resp.model_dump(mode="json")}
    results = [AgentResult(**r) for r in state["results"]]
    status, answer, code = compose_answer(d, results)
    routing = {"rule": d["rule"], "scores": d["scores"], "operands": d["operands"],
               "plan": [f"{i}:{s['path']}.{s['operation']}"
                        + (f"<-{s['depends_on']}" if s.get("depends_on") is not None else "")
                        for i, s in enumerate(d["plan"])]}
    resp = MultiPathResponse(
        request_id=state["request_id"], route=d["route"], status=status, answer=answer,
        paths_used=["decision"] + [r.path for r in results], results=results,
        reason_code=code, routing=routing)
    return {"response": resp.model_dump(mode="json")}


# ---------------------------------------------------------------- control
def select_path(state: MultiPathState) -> str:
    """Branch after decode, and after every path node (the 'next PC' mux)."""
    d = state["decision"]
    if d is None or d["route"] in ("unsupported", "ambiguous") or not d["plan"]:
        return "reject" if state["pc"] == 0 else "assemble"
    if state["pc"] >= len(d["plan"]):
        return "assemble"
    return "database_path" if d["plan"][state["pc"]]["path"] == "database" else "code_path"


def build_graph():
    g = StateGraph(MultiPathState)
    for name, fn in [("decide", decide), ("database_path", database_path),
                     ("code_path", code_path), ("reject", reject), ("assemble", assemble)]:
        g.add_node(name, fn)
    g.add_edge(START, "decide")
    targets = ["database_path", "code_path", "reject", "assemble"]
    g.add_conditional_edges("decide", select_path, targets)
    g.add_conditional_edges("database_path", select_path, targets)
    g.add_conditional_edges("code_path", select_path, targets)
    g.add_edge("reject", "assemble")
    g.add_edge("assemble", END)
    return g.compile()


GRAPH = build_graph()


def run(request_id: str, caller: dict, text: str) -> dict[str, Any]:
    out = GRAPH.invoke({"request_id": request_id, "caller": caller, "text": text,
                        "decision": None, "decision_result": None, "pc": 0, "results": [],
                        "response": None}, {"recursion_limit": 25})
    return out["response"]
