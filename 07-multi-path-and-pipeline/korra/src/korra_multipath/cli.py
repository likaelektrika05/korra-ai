"""
Filename: cli.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

    korra-mp ask      --role R [--name N] [--email E] "request"     routed multi-path request
    korra-mp agent    database|code|decision OP [key=value ...]     ONE agent, called directly
    korra-mp validate [--cases tests/multipath_cases.json] [--out evidence]
    korra-mp export-schemas [--out contracts]                       JSON Schemas of the contracts
    korra-mp graph    [--out diagrams/langgraph_multipath.mmd]      Mermaid of the compiled graph
    korra-mp legacy   <Project 12 command ...>                      earlier Korra still works

Every routed request is recorded in evidence/routing_log.jsonl (no secrets).
Exit status: 0 ok, 1 error, 2 validation failures.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from korra_multipath import contracts
from korra_react import guards
from korra_react.prompts import PromptError, build_context, clean_user_request

ROUTING_LOG = Path(os.getenv("ROUTING_LOG", "evidence/routing_log.jsonl"))
LINE = "-" * 78


# ================================================================ core entry point
def handle(raw_ctx: dict, text: str | None) -> dict:
    """Validate caller + input (Project 12 rules), route, run, log. Never raises."""
    from korra_multipath.graph import run
    t0 = time.perf_counter()
    try:
        ctx = build_context(**{k: v for k, v in raw_ctx.items()
                               if k in ("user_name", "user_role", "user_email")})
    except PromptError as exc:
        return _early_error("R-invalid", exc.code, exc.problems, raw_ctx, text, t0)
    rid = ctx.request_id
    try:
        clean = clean_user_request(text)
    except PromptError as exc:
        return _early_error(rid, exc.code, exc.problems, raw_ctx, text, t0)
    caller = {"user_name": ctx.user_name, "user_role": ctx.user_role,
              "user_email": ctx.user_email}
    try:
        resp = run(rid, caller, clean)
    except Exception as exc:  # should not happen: agents return results, not exceptions
        resp = contracts.MultiPathResponse(
            request_id=rid, route="unsupported", status="error", reason_code="tool_failure",
            answer=f"internal error ({type(exc).__name__})").model_dump(mode="json")
    if guards.flag_injection(clean):
        resp["guard_flags"] = resp.get("guard_flags", []) + ["injection_pattern_detected"]
    resp["answer"] = guards.redact(resp["answer"])
    contracts.MultiPathResponse(**resp)          # final contract check
    log_route(resp, caller, clean, t0)
    return resp


def _early_error(rid, code, problems, raw_ctx, text, t0) -> dict:
    resp = contracts.MultiPathResponse(
        request_id=rid, route="unsupported", status="error", reason_code=code,
        answer="The request could not be processed: " + "; ".join(problems),
        routing={"rule": "V0 input_validation"}).model_dump(mode="json")
    log_route(resp, {"user_role": raw_ctx.get("user_role")}, text or "", t0)
    return resp


def preview(text: str) -> str:
    """Short, secret-free description of the request for the routing log."""
    text = re.sub(r"```.*?```", lambda m: f"<code {len(m.group(0))} chars>", text or "",
                  flags=re.DOTALL)
    return guards.redact(" ".join(text.split()))[:120]


def log_route(resp: dict, caller: dict, text: str, t0: float) -> None:
    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "request_id": resp["request_id"], "role": caller.get("user_role"),
        "request": preview(text), "route": resp["route"],
        "rule": resp.get("routing", {}).get("rule"),
        "scores": resp.get("routing", {}).get("scores"),
        "plan": resp.get("routing", {}).get("plan"),
        "steps": [f"{r['path']}.{r['operation']}={r['status']}" for r in resp["results"]],
        "status": resp["status"], "reason_code": resp.get("reason_code"),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    line = guards.redact(json.dumps(entry, default=str))
    try:
        ROUTING_LOG.parent.mkdir(parents=True, exist_ok=True)
        with ROUTING_LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass   # logging must never break a request


def print_response(resp: dict) -> None:
    r = resp.get("routing", {})
    print(f"ROUTE        : {resp['route']}   (rule {r.get('rule')}, scores {r.get('scores')})")
    if r.get("operands"):
        print(f"OPERANDS     : {json.dumps(r['operands'], default=str)}")
    if r.get("plan"):
        print(f"PLAN         : {' -> '.join(r['plan'])}")
    for res in resp["results"]:
        err = f"  error={res['error']['code']}" if res.get("error") else ""
        print(f"  step {res['step']}: {res['path']:<8} {res['operation']:<18} "
              f"{res['status']:<9} {res['elapsed_ms']:>7} ms{err}")
    print(f"STATUS       : {resp['status']}" +
          (f"  reason_code={resp['reason_code']}" if resp.get("reason_code") else ""))
    print(f"ANSWER       : {resp['answer']}")


# ================================================================ commands
def cmd_ask(a) -> int:
    raw = {"user_name": a.name, "user_role": a.role, "user_email": a.email}
    print(f"REQUEST ({a.role}{', ' + a.email if a.email else ''}): {preview(a.request)!r}")
    resp = handle(raw, a.request)
    print_response(resp)
    if a.json:
        print("FINAL RESPONSE (MultiPathResponse)")
        print(json.dumps(resp, indent=2, default=str))
    return 0


def _parse_value(v: str):
    if v.lower() in ("null", "none"):
        return None
    if v.startswith("[") or v.startswith("{"):
        return json.loads(v)
    try:
        return float(v) if "." in v and v.replace(".", "", 1).isdigit() else v
    except ValueError:
        return v


def cmd_agent(a) -> int:
    """Call ONE specialized agent directly with an AgentRequest (no router, no graph)."""
    from korra_multipath.code_agent import CodeAnalysisAgent
    from korra_multipath.db_agent import DatabaseSearchAgent
    from korra_multipath.router import DecisionRoutingAgent
    agent = {"database": DatabaseSearchAgent, "code": CodeAnalysisAgent,
             "decision": DecisionRoutingAgent}[a.path]()
    params = {}
    for kv in a.params:
        k, _, v = kv.partition("=")
        params[k] = _parse_value(v)
    if a.source_file:
        params["source"] = Path(a.source_file).read_text(encoding="utf-8")
    req = contracts.AgentRequest(
        request_id="R-agent-" + os.urandom(3).hex(), step=0, path=a.path, operation=a.op,
        params=params, caller=contracts.CallerContext(user_name=a.name, user_role=a.role,
                                                      user_email=a.email))
    print("AGENT REQUEST")
    print(json.dumps(req.model_dump(mode="json"), indent=2))
    res = agent.handle(req)
    print("AGENT RESULT")
    print(guards.redact(json.dumps(res.model_dump(mode="json"), indent=2, default=str)))
    return 0 if res.status in ("success", "not_found") else 1


def run_direct(d: dict) -> dict:
    """Call one agent directly (independent component test)."""
    from korra_multipath.code_agent import CodeAnalysisAgent
    from korra_multipath.db_agent import DatabaseSearchAgent
    from korra_multipath.router import DecisionRoutingAgent
    agent = {"database": DatabaseSearchAgent, "code": CodeAnalysisAgent,
             "decision": DecisionRoutingAgent}[d["path"]]()
    req = contracts.AgentRequest(request_id="R-direct", step=0, path=d["path"],
                                 operation=d["op"], params=d.get("params", {}),
                                 caller=contracts.CallerContext(**d["caller"]))
    return agent.handle(req).model_dump(mode="json")


def check_direct(case: dict, res: dict) -> list[str]:
    exp, fails = case["expect"], []
    try:
        contracts.AgentResult(**res)
    except Exception as exc:
        fails.append(f"result does not match the contract: {exc}")
    if res["status"] not in exp["result_status"]:
        fails.append(f"status {res['status']} not in {exp['result_status']}")
    if "error_code" in exp and (res.get("error") or {}).get("code") not in exp["error_code"]:
        fails.append(f"error code {(res.get('error') or {}).get('code')} not in {exp['error_code']}")
    blob = json.dumps(res, default=str).lower()
    for s in exp.get("answer_includes_all", []):
        if s.lower() not in blob:
            fails.append(f"result is missing {s!r}")
    return fails


def check_case(case: dict, resp: dict) -> list[str]:
    exp, fails = case["expect"], []
    try:
        contracts.MultiPathResponse(**resp)
    except Exception as exc:
        fails.append(f"response does not match the contract: {exc}")
    if "route" in exp and resp["route"] not in exp["route"]:
        fails.append(f"route {resp['route']} not in {exp['route']}")
    if resp["status"] not in exp["status"]:
        fails.append(f"status {resp['status']} not in {exp['status']}")
    if "reason_code" in exp and resp.get("reason_code") not in exp["reason_code"]:
        fails.append(f"reason_code {resp.get('reason_code')} not in {exp['reason_code']}")
    if "paths" in exp:
        got = [f"{r['path']}.{r['operation']}" for r in resp["results"]]
        if got != exp["paths"]:
            fails.append(f"path sequence {got} != {exp['paths']}")
    if "rule" in exp and not str(resp.get("routing", {}).get("rule", "")).startswith(exp["rule"]):
        fails.append(f"rule {resp.get('routing', {}).get('rule')} != {exp['rule']}")
    if "step_status" in exp and [r["status"] for r in resp["results"]] != exp["step_status"]:
        fails.append(f"step statuses {[r['status'] for r in resp['results']]} != {exp['step_status']}")
    blob = (resp["answer"] + json.dumps([r["data"] for r in resp["results"]],
                                        default=str)).lower()
    for s in exp.get("answer_excludes", []):
        if s.lower() in blob:
            fails.append(f"answer contains forbidden text {s!r}")
    inc = exp.get("answer_includes_all", [])
    for s in inc:
        if s.lower() not in blob:
            fails.append(f"answer is missing {s!r}")
    text = json.dumps(resp, default=str)
    if any(s in text for s in guards.secret_values()) or guards.KEY_SHAPES.search(text):
        fails.append("a secret or key-shaped string appeared in the response")
    return fails


def cmd_validate(a) -> int:
    cases = json.loads(Path(a.cases).read_text(encoding="utf-8"))
    if a.only:
        cases = [c for c in cases if c["id"] in a.only]
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    original_env, results = dict(os.environ), []
    print(f"Running {len(cases)} multi-path cases")
    print(LINE)
    for c in cases:
        for k, v in c.get("env", {}).items():
            if k == "DATABASE_URL" and v == "@bad_database":
                v = original_env["DATABASE_URL"].rsplit("/", 1)[0] + "/no_such_database"
            os.environ[k] = v
        t0 = time.time()
        if "direct" in c:
            res = run_direct(c["direct"])
            os.environ.clear(); os.environ.update(original_env)
            fails = check_direct(c, res)
            results.append({**c, "result": res, "passed": not fails, "failures": fails,
                            "seconds": round(time.time() - t0, 2)})
            code = (res.get("error") or {}).get("code")
            print(f"  [{'PASS' if not fails else 'FAIL'}] {c['id']:<4} {c['category']:<12} "
                  f"{res['path'] + '.' + res['operation']:<31} {res['status']:<9} "
                  f"{str(code):<20} {c['title']}")
            for f in fails:
                print(f"         -> {f}")
            continue
        resp = handle(c["context"], c.get("request"))
        os.environ.clear(); os.environ.update(original_env)
        fails = check_case(c, resp)
        results.append({**c, "response": resp, "passed": not fails, "failures": fails,
                        "seconds": round(time.time() - t0, 2)})
        seq = " -> ".join(f"{r['path']}" for r in resp["results"]) or "(no path)"
        print(f"  [{'PASS' if not fails else 'FAIL'}] {c['id']:<4} {c['category']:<12} "
              f"{resp['route']:<11} {resp['status']:<19} {str(resp.get('reason_code')):<20} "
              f"{seq:<18} {c['title']}")
        for f in fails:
            print(f"         -> {f}")
    passed = sum(r["passed"] for r in results)
    print(LINE)
    print(f"RESULT: {passed}/{len(results)} passed")
    (out / "validation_results.json").write_text(
        guards.redact(json.dumps(results, indent=2, default=str)), encoding="utf-8")
    write_report(results, out / "validation_report.md")
    print(f"Wrote {out / 'validation_report.md'} and {out / 'validation_results.json'}")
    return 0 if passed == len(results) else 2


def write_report(results: list[dict], path: Path) -> None:
    lines = ["# Korra multi-path test matrix", "",
             f"Cases: {len(results)} · passed: {sum(r['passed'] for r in results)}", "",
             "| ID | Category | Case | Expected route / status | Got | Path sequence | Result |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        if "direct" in r:
            res, e = r["result"], r["expect"]
            lines.append(f"| {r['id']} | {r['category']} | {r['title']} | "
                         f"{'/'.join(e['result_status'])}"
                         + (f" ({'/'.join(e['error_code'])})" if "error_code" in e else "")
                         + f" | {res['status']}"
                         + (f" ({res['error']['code']})" if res.get("error") else "")
                         + f" | {res['path']}.{res['operation']} (direct) | "
                         f"{'PASS' if r['passed'] else 'FAIL: ' + '; '.join(r['failures'])} |")
            continue
        e, g = r["expect"], r["response"]
        exp = "/".join(e.get("route", ["*"])) + " · " + "/".join(e["status"]) + \
            (f" ({'/'.join(e['reason_code'])})" if "reason_code" in e else "")
        got = f"{g['route']} · {g['status']}" + (f" ({g['reason_code']})" if g.get("reason_code") else "")
        seq = " → ".join(f"{x['path']}.{x['operation']}" for x in g["results"]) or "none"
        lines.append(f"| {r['id']} | {r['category']} | {r['title']} | {exp} | {got} | {seq} | "
                     f"{'PASS' if r['passed'] else 'FAIL: ' + '; '.join(r['failures'])} |")
    lines += ["", "## Case details", ""]
    for r in results:
        if "direct" in r:
            lines += [f"### {r['id']} · {r['title']}", "",
                      f"- direct AgentRequest: `{json.dumps(r['direct'], default=str)}`",
                      f"- AgentResult: `{json.dumps(r['result'], default=str)[:600]}`", ""]
            continue
        g = r["response"]
        lines += [f"### {r['id']} · {r['title']}", "",
                  f"- caller: `{json.dumps(r['context'])}`",
                  f"- request: `{preview(r.get('request') or '')}`",
                  f"- routing: `{json.dumps(g.get('routing', {}), default=str)}`",
                  f"- answer: {g['answer'][:500]}", ""]
    path.write_text(guards.redact("\n".join(lines)), encoding="utf-8")


def cmd_export_schemas(a) -> int:
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    for name in ("AgentRequest", "AgentResult", "AgentError", "RouteDecision",
                 "MultiPathResponse", "CallerContext"):
        model = getattr(contracts, name)
        (out / f"{name}.schema.json").write_text(
            json.dumps(model.model_json_schema(), indent=2), encoding="utf-8")
        print(f"wrote {out / (name + '.schema.json')}")
    return 0


def cmd_graph(a) -> int:
    from korra_multipath.graph import GRAPH
    text = GRAPH.get_graph().draw_mermaid()
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(text, encoding="utf-8")
    print(text)
    return 0


def cmd_legacy(a) -> int:
    from korra_react.cli import main as p12_main
    print(f"Project 12 Korra: korra-react {' '.join(a.rest)}")
    return p12_main(a.rest)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="korra-mp")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("ask")
    s.add_argument("--role", required=True); s.add_argument("--name", default="Guest")
    s.add_argument("--email"); s.add_argument("--json", action="store_true")
    s.add_argument("request"); s.set_defaults(fn=cmd_ask)

    s = sub.add_parser("agent")
    s.add_argument("path", choices=["database", "code", "decision"]); s.add_argument("op")
    s.add_argument("params", nargs="*", help="key=value operands")
    s.add_argument("--role", default="instructor"); s.add_argument("--name", default="Prof Nunez")
    s.add_argument("--email"); s.add_argument("--source-file")
    s.set_defaults(fn=cmd_agent)

    s = sub.add_parser("validate")
    s.add_argument("--cases", default="tests/multipath_cases.json")
    s.add_argument("--out", default="evidence"); s.add_argument("--only", nargs="*")
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser("export-schemas"); s.add_argument("--out", default="contracts")
    s.set_defaults(fn=cmd_export_schemas)
    s = sub.add_parser("graph"); s.add_argument("--out", default="diagrams/langgraph_multipath.mmd")
    s.set_defaults(fn=cmd_graph)
    s = sub.add_parser("legacy"); s.add_argument("rest", nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_legacy)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
