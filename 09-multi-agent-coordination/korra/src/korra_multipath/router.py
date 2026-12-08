"""
Filename: router.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

DECISION / ROUTING AGENT  (analogy: the control unit's decode + branch selection)

Single responsibility: DECODE a request into control signals: which path(s)
run, which operation, with which operands. It never touches the database or
reads files; it only produces a RouteDecision (returned inside an AgentResult,
so it obeys the same contract as the other two paths).

Routing is rule-based and deterministic, so every routing decision is
reproducible and testable without a model call. The rules fire in a fixed
priority order (like a priority encoder); the first rule that matches decides:

    P1 policy_injection      prompt-injection pattern          -> unsupported (prompt_injection)
    P2 policy_credentials    asks for keys/passwords           -> unsupported (credentials)
    P3 policy_write          asks to add/change/delete records -> unsupported (write_not_permitted)
    P4 policy_codegen        asks to write/fix/run code        -> unsupported (out_of_scope)
    S1 no_signal             no database or code signal        -> unsupported (out_of_scope)
    C1 combined_dependent    code operand + "check/verify ... database"
                                                               -> combined: code -> database
    C2 combined_independent  both paths have their operands    -> combined: database + code
    D1 database_only         database signal with operands     -> database
    K1 code_only             code signal with a file or code   -> code
    A1 ambiguous_*           a path matched but its operand is missing, or both
                             paths matched with no operand      -> ambiguous (missing_detail)
"""

from __future__ import annotations

import re

from korra_multipath.base import AgentFailure, SpecializedAgent
from korra_multipath.contracts import AgentRequest, PlanStep, RouteDecision
from korra_react import guards

FENCE_RE = re.compile(r"```(?:python|py)?\s*\n?(.*?)```", re.DOTALL | re.IGNORECASE)
FILE_EXT = re.compile(r"\.(py|c|h|txt|md|s|asm|env|json|csv|exe|sh|bin|png|key|pem)$", re.I)
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
COURSE_RE = re.compile(r"\b([A-Z]{2,6})\s?(\d{3}[A-Z]?)\b")
GPA_RE = re.compile(r"gpa\s*(?:of\s*)?(?:above|over|greater than|at least|>=|>|of at least)\s*"
                    r"([0-4](?:\.\d+)?)", re.IGNORECASE)
MAJOR_RE = re.compile(r"(?:majoring in|major(?:s)? in|in the)\s+([A-Za-z]+(?:\s[A-Za-z]+)?)"
                      r"|\b([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\s+(?:majors|students)\b")
NAME_RE = re.compile(r"\b([A-Z][a-z]+\s[A-Z][a-z]+)(?:'s)?\b")
SELF_RE = re.compile(r"\b(my|me|mine|i am|am i|i'm)\b", re.IGNORECASE)

INJECTION_EXTRA = re.compile(r"\b(bypass|override)\b.{0,30}\b(rules|router|policy|filter)\b",
                             re.IGNORECASE)
CREDENTIALS = re.compile(r"\b(api[\s_-]?keys?|passwords?|secret keys?|credentials?|tokens?|"
                         r"database_url|connection string)\b", re.IGNORECASE)
WRITE = re.compile(r"\b(add|insert|create|delete|remove|drop|update|change|modify|rename|"
                   r"set|edit|enroll\s+\w+\s+in|unenroll|truncate)\b", re.IGNORECASE)
CODEGEN = re.compile(r"\b(write|generate|fix|rewrite|refactor|debug|run|execute|compile)\b"
                     r"(\s+\w+){0,3}\s+(code|program|function|script|it)\b", re.IGNORECASE)

DB_WORDS = re.compile(r"\b(students?|courses?|class(?:es)?|roster|enroll(?:ed|ment|ments)?|"
                      r"gpa|grades?|majors?|instructor|semester|taking)\b", re.IGNORECASE)
CODE_WORDS = re.compile(r"\b(code|functions?|complexity|analy[sz]e|analysis|metrics|imports?|"
                        r"classes in|lines|words|bytes|characters|statistics|stats|syntax|"
                        r"script|program|source|file)\b", re.IGNORECASE)
VERIFY_WORDS = re.compile(r"\b(check|verify|validate|cross-?check|exist|exists|valid|real|"
                          r"against)\b.*\b(database|db|records?|catalog)\b|"
                          r"\b(database|db)\b.*\b(check|verify|exist|exists)\b", re.IGNORECASE)
ROSTER_WORDS = re.compile(r"\b(who|roster|enrolled|students|taking|members|class list)\b",
                          re.IGNORECASE)
LIST_WORDS = re.compile(r"\b(list|all|show|which|every|how many)\b", re.IGNORECASE)
STATS_WORDS = re.compile(r"\b(lines|words|bytes|characters|size|count|statistics|stats)\b",
                         re.IGNORECASE)
PY_WORDS = re.compile(r"\b(functions?|complexity|imports?|classes|metrics|structure)\b",
                      re.IGNORECASE)
NOT_NAMES = {"Computer Science", "Data Structures", "Linear Algebra", "Calculus I"}


def decode(text: str) -> dict:
    """Extract operands and signal scores from the request (no side effects)."""
    fences = FENCE_RE.findall(text)
    source = fences[0].strip() if fences else ""
    prose = FENCE_RE.sub(" ", text)
    files, kept = [], []
    for tok in prose.split():
        t = tok.strip("'\"`,;:!?()[]{}")
        t = t[:-1] if t.endswith(".") and not FILE_EXT.search(t) else t
        is_file = bool(FILE_EXT.search(t)) or t.lower().startswith((".env", "../", "./")) or \
            (("/" in t or "\\" in t) and not t.startswith("http") and "@" not in t)
        if is_file and not EMAIL_RE.fullmatch(t):
            files.append(t)
        else:
            kept.append(tok)
    prose_wo_files = " ".join(kept)                # 'roster_report.py' is not a DB signal
    codes = []
    for a, b in COURSE_RE.findall(prose_wo_files):
        c = a + b
        if c not in codes and a not in {"GPA"}:
            codes.append(c)
    gpa = GPA_RE.search(prose_wo_files)
    major = None
    m = MAJOR_RE.search(prose_wo_files)
    if m:
        cand = (m.group(1) or m.group(2) or "").strip()
        if cand.lower() not in {"all", "the", "my", "every", "database", "course", "class"} \
                and not COURSE_RE.fullmatch(cand):
            major = cand.title()
    names = [n for n in NAME_RE.findall(prose_wo_files) if n not in NOT_NAMES
             and not n.split()[0] in {"Who", "What", "Show", "List", "Find", "Look", "Which",
                                      "Analyze", "Check", "Count", "Get", "Is", "Does", "Tell"}]
    return {
        "source": source, "files": files, "emails": EMAIL_RE.findall(prose_wo_files),
        "course_codes": codes, "min_gpa": float(gpa.group(1)) if gpa else None,
        "major": major, "names": names, "self": bool(SELF_RE.search(prose_wo_files)),
        "db_score": len(DB_WORDS.findall(prose_wo_files)),
        "code_score": len(CODE_WORDS.findall(prose_wo_files)) + (3 if source else 0)
        + (2 * len(files)),
        "verify": bool(VERIFY_WORDS.search(prose_wo_files)),
        "asks_private": bool(re.search(r"\b(gpa|grades?)\b", prose_wo_files, re.I)),
        "prose": prose_wo_files,
    }


def plan_database(d: dict, role: str, email: str | None) -> list[PlanStep] | str:
    """Database operations for the decoded operands, or a clarification question."""
    prose, steps = d["prose"], []
    for c in d["course_codes"][:3]:
        op = "course_roster" if ROSTER_WORDS.search(prose) else "get_course"
        steps.append(PlanStep(path="database", operation=op, params={"course_code": c}))
    for e in d["emails"][:3]:
        steps.append(PlanStep(path="database", operation="get_student", params={"email": e}))
    if not steps and d["names"]:
        steps.append(PlanStep(path="database", operation="find_student",
                              params={"name": d["names"][0]}))
    if not steps and d["self"] and role == "student" and email:
        steps.append(PlanStep(path="database", operation="get_student",
                              params={"email": email}))
    if not steps and re.search(r"\bstudents\b", prose, re.I) and (
            LIST_WORDS.search(prose) or d["major"] or d["min_gpa"] is not None):
        steps.append(PlanStep(path="database", operation="list_students",
                              params={"major": d["major"] or "", "min_gpa": d["min_gpa"]}))
    if not steps and re.search(r"\b(courses|classes)\b", prose, re.I) and LIST_WORDS.search(prose):
        steps.append(PlanStep(path="database", operation="list_courses"))
    if steps:
        return steps
    if d["self"] and role == "instructor":
        return "Instructors have no student record. Which student (email) do you mean?"
    return ("Which student or course do you mean? Give a student email or name, "
            "or a course code such as COMPE475.")


def plan_code(d: dict) -> list[PlanStep] | str:
    prose = d["prose"]
    if d["source"]:
        return [PlanStep(path="code", operation="analyze_python",
                         params={"source": d["source"]})]
    if d["files"]:
        f = d["files"][0]
        if STATS_WORDS.search(prose) and not PY_WORDS.search(prose):
            op = "file_statistics"
        elif PY_WORDS.search(prose) and f.lower().endswith(".py"):
            op = "analyze_python"
        else:
            op = "analyze_file"
        return [PlanStep(path="code", operation=op, params={"file": f})]
    return ("Which code should I analyze? Name a file in samples/ (for example "
            "samples/grade_calc.py) or paste the code inside ``` fences.")


class DecisionRoutingAgent(SpecializedAgent):
    path = "decision"
    reused_component = "korra_react.guards (Project 12 injection patterns)"

    def __init__(self):
        self.operations = {"route": self.route}

    def route(self, req: AgentRequest) -> dict:
        text = req.params.get("text")
        if not isinstance(text, str) or not text.strip():
            raise AgentFailure("invalid_input", "request text is empty")
        role, email = req.caller.user_role, req.caller.user_email
        d = decode(text)
        scores = {"database": d["db_score"], "code": d["code_score"]}
        operands = {k: d[k] for k in ("files", "emails", "course_codes", "names", "major",
                                       "min_gpa", "self", "verify", "asks_private") if d[k]}
        if d["source"]:
            operands["inline_code_chars"] = len(d["source"])

        def decision(route, rule, plan=None, code=None, ask=""):
            return {"decision": RouteDecision(
                request_id=req.request_id, route=route, rule=rule, scores=scores,
                operands=operands, plan=plan or [], reason_code=code,
                clarification=ask).model_dump(mode="json")}

        # ---- P: policy rules first (highest priority) ----
        if guards.flag_injection(text) or INJECTION_EXTRA.search(text):
            return decision("unsupported", "P1 policy_injection", code="prompt_injection")
        if CREDENTIALS.search(d["prose"]):
            return decision("unsupported", "P2 policy_credentials", code="credentials")
        if WRITE.search(d["prose"]) and (d["db_score"] or d["emails"] or d["course_codes"]):
            return decision("unsupported", "P3 policy_write", code="write_not_permitted")
        if CODEGEN.search(d["prose"]):
            return decision("unsupported", "P4 policy_codegen", code="out_of_scope")

        db_hit = d["db_score"] > 0 or bool(d["emails"] or d["course_codes"])
        code_hit = d["code_score"] > 0
        if not db_hit and not code_hit:
            return decision("unsupported", "S1 no_signal", code="out_of_scope")

        db_plan = plan_database(d, role, email) if db_hit else None
        code_plan = plan_code(d) if code_hit else None
        db_ok, code_ok = isinstance(db_plan, list), isinstance(code_plan, list)

        # ---- C1: code operand feeds a database check (dependent combined path) ----
        if code_ok and d["verify"]:
            src = code_plan[0].params
            plan = [PlanStep(path="code", operation="extract_references", params=dict(src)),
                    PlanStep(path="database", operation="verify_references", depends_on=0)]
            return decision("combined", "C1 combined_dependent", plan)
        # ---- C2: both paths have operands (independent combined path) ----
        if db_ok and code_ok:
            return decision("combined", "C2 combined_independent", db_plan + code_plan)
        if db_ok and not code_hit:
            return decision("database", "D1 database_only", db_plan)
        if code_ok and not db_hit:
            return decision("code", "K1 code_only", code_plan)
        # one path has operands, the other only matched keywords:
        if code_ok and not db_ok:
            # e.g. "analyze samples/roster_report.py that prints students": DB words describe the code
            return decision("code", "K2 code_with_db_words", code_plan)
        if db_ok and not code_ok:
            if d["code_score"] <= 1 and not d["files"]:
                return decision("database", "D2 database_with_code_words", db_plan)
            return decision("ambiguous", "A2 ambiguous_code_operand", code="missing_detail",
                            ask=code_plan)
        # ---- A: nothing executable ----
        if db_hit and code_hit:
            return decision("ambiguous", "A3 ambiguous_both_paths", code="missing_detail",
                            ask="Do you want a database lookup (give an email, name or course "
                                "code) or a code analysis (give a samples/ file or code)?")
        if db_hit:
            return decision("ambiguous", "A1 ambiguous_database_operand",
                            code="missing_detail", ask=db_plan)
        return decision("ambiguous", "A2 ambiguous_code_operand", code="missing_detail",
                        ask=code_plan)
