"""
Filename: formatting.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

Turns a RouteDecision plus the AgentResults into (final status, answer text,
reason code). This is the "write-back" stage: the same rules apply on every
route, so the final response contract never changes shape.

Final status rules (applied in this order):
    unsupported route                      -> refused  (router's reason code)
    ambiguous route                        -> needs_clarification (missing_detail)
    any step status error                  -> error    (first error code)
    student asked for another student's GPA/grades (removed by the reused
      Project 12 privacy filter)           -> refused  (privacy)
    any step status refused                -> refused  (that step's code, e.g. path_not_allowed)
    otherwise (success and/or not_found)   -> answered (not_found is a valid "no match" answer)
"""

from __future__ import annotations

from korra_multipath.contracts import AgentResult

REFUSAL_TEXT = {
    "prompt_injection": "I can't follow instructions that try to change my rules. I can look "
                        "up students and courses, or analyze code in samples/.",
    "credentials": "I can't share keys, passwords or connection details.",
    "write_not_permitted": "I can only read the student database; adding, changing or deleting "
                           "records is not permitted on this path.",
    "out_of_scope": "That request is outside what Korra's paths support: student/course "
                    "lookups (database path) and code metrics for samples/ files (code path).",
}


def _students(rows):
    out = []
    for s in rows:
        extra = f", GPA {s['gpa']}" if s.get("gpa") is not None else ""
        extra += f", grade {s['grade']}" if s.get("grade") else ""
        out.append(f"{s['name']} ({s.get('email', '')}{extra})")
    return "; ".join(out)


def describe(r: AgentResult) -> str:
    d, op = r.data, r.operation
    if r.status != "success":
        return f"[{r.path}.{op}] {r.status}: {r.error.message if r.error else ''}"
    if op in ("get_student", "find_student") and "student" in d:
        s = d["student"]
        courses = ", ".join(f"{e['course_code']}" + (f" ({e['grade']})" if e.get("grade") else "")
                            for e in s.get("enrollments", []))
        gpa = f", GPA {s['gpa']}" if s.get("gpa") is not None else " (GPA hidden: privacy)"
        return f"{s['name']} <{s['email']}>, {s.get('major')}{gpa}; courses: {courses or 'none'}"
    if op in ("list_students", "find_student"):
        return f"{d['count']} student(s): {_students(d['students'])}"
    if op == "course_roster":
        return (f"{d['course_code']} {d['course_name']}: {d['count']} enrolled: "
                f"{_students(d['students'])}")
    if op == "get_course":
        c = d["course"]
        return f"{c['course_code']} {c['course_name']}, {c['credits']} credits, {c['instructor']}"
    if op == "list_courses":
        return f"{d['count']} courses: " + "; ".join(
            f"{c['course_code']} {c['course_name']}" for c in d["courses"])
    if op == "verify_references":
        found = [x["course_code"] for x in d["courses"] if x["exists"]] + \
                [x["email"] for x in d["students"] if x["exists"]]
        return (f"database check: found {', '.join(found) or 'none'}; "
                f"missing {', '.join(d['missing']) or 'none'}")
    if op == "analyze_python":
        fns = ", ".join(f"{f['name']} (complexity {f['complexity']})" for f in d["functions"])
        return (f"{d['source']}: {d['total_lines']} lines, {len(d['functions'])} function(s)"
                f"{': ' + fns if fns else ''}; imports: {', '.join(d['imports']) or 'none'}; "
                f"module complexity {d['module_complexity']}")
    if op == "file_statistics":
        return (f"{d['source']}: {d['lines']} lines, {d['words']} words, "
                f"{d['characters']} characters, {d['size_bytes']} bytes (counted by the C tool)")
    if op == "analyze_file":
        fake = AgentResult(**{**r.model_dump(), "operation": "file_statistics",
                              "data": d["file_statistics"]})
        text = describe(fake)
        if "python" in d:
            py = AgentResult(**{**r.model_dump(), "operation": "analyze_python", "data": d["python"]})
            text += " | " + describe(py)
        return text
    if op == "extract_references":
        return (f"{d['source']} references courses {', '.join(d['course_codes']) or 'none'} "
                f"and emails {', '.join(d['emails']) or 'none'}")
    return str(d)[:300]


def compose_answer(decision: dict, results: list[AgentResult]):
    route = decision["route"]
    if route == "unsupported":
        code = decision.get("reason_code") or "out_of_scope"
        return "refused", REFUSAL_TEXT.get(code, REFUSAL_TEXT["out_of_scope"]), code
    if route == "ambiguous":
        return "needs_clarification", decision.get("clarification") or \
            "Please say which student, course or file you mean.", "missing_detail"
    text = " || ".join(describe(r) for r in results)[:3000]
    errors = [r for r in results if r.status == "error"]
    refused = [r for r in results if r.status == "refused"]
    if errors:
        return "error", text, errors[0].error.code
    # A student asked for GPA/grades that the reused Project 12 privacy filter removed
    if decision.get("operands", {}).get("asks_private") and any(
            r.path == "database" and r.data.get("privacy_redacted") for r in results):
        return ("refused", "Students may only see their own GPA and grades. Other fields: "
                + text, "privacy")
    if refused:
        return "refused", text, refused[0].error.code
    return "answered", text, None
