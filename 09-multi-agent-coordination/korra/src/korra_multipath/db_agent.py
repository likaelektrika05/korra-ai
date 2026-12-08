"""
Filename: db_agent.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

DATABASE SEARCH AGENT  (analogy: the memory-reference path, lw/sw -> here read-only "loads")

Single responsibility: read records from the Project 10 student database.
It does not parse natural language and does not write anything.

Reuses, through their documented @tool interfaces (no copy of the SQL):
    korra_react.tools.list_students / get_student / list_courses / course_roster
    (Project 12, which reuse the Project 10 PostgreSQL schema)
The Project 12 role-based privacy filter therefore still applies: a student
caller never receives another student's GPA or grades.

Agent-specific state: none kept between requests. DATABASE_URL is read from
the environment on each call by the reused tools; the caller's role/email are
placed in Project 12's per-request context variables for the duration of the call.
"""

from __future__ import annotations

import re

from korra_multipath.base import AgentFailure, SpecializedAgent, require
from korra_multipath.contracts import AgentRequest
from korra_react import tools as p12

COURSE_RE = re.compile(r"^[A-Z]{2,6}\d{2,4}[A-Z]?$")


def _call(tool, **args) -> dict:
    """Invoke a Project 12 tool and convert its status into the shared contract."""
    out = tool.invoke({"reason": "Project 14 database path step", **args})
    status = out.get("status")
    if status == "error":
        msg = out.get("error", "database error")
        code = "tool_failure" if "unavailable" in msg else "invalid_input"
        raise AgentFailure(code, msg)
    if status == "refused":
        raise AgentFailure("privacy", out.get("error", "not permitted"), status="refused")
    if status == "not_found":
        raise AgentFailure("not_found", out.get("message", "no matching record"),
                           status="not_found")
    out.pop("status", None)
    return out


class DatabaseSearchAgent(SpecializedAgent):
    path = "database"
    reused_component = "korra_react.tools (Project 12 / Project 10 database)"

    def __init__(self):
        self.operations = {
            "list_students": self.list_students, "get_student": self.get_student,
            "find_student": self.find_student, "list_courses": self.list_courses,
            "get_course": self.get_course, "course_roster": self.course_roster,
            "verify_references": self.verify_references,
        }

    def handle(self, req: AgentRequest):
        # Per-request caller identity for the reused privacy filter (contextvars:
        # isolated per request, reset afterwards -> no shared mutable state)
        t1 = p12.CURRENT_ROLE.set(req.caller.user_role)
        t2 = p12.CURRENT_EMAIL.set(req.caller.user_email)
        try:
            return super().handle(req)
        finally:
            p12.CURRENT_ROLE.reset(t1)
            p12.CURRENT_EMAIL.reset(t2)

    # ---------------------------------------------------------------- operations
    def list_students(self, req: AgentRequest) -> dict:
        p = req.params
        min_gpa = p.get("min_gpa")
        if min_gpa is not None:
            try:
                min_gpa = float(min_gpa)
            except (TypeError, ValueError):
                raise AgentFailure("invalid_input", "min_gpa must be a number")
        return _call(p12.list_students, major=str(p.get("major", "") or ""), min_gpa=min_gpa)

    def get_student(self, req: AgentRequest) -> dict:
        email = require(req.params, "email").strip().lower()
        if "@" not in email:
            raise AgentFailure("invalid_input", "a full email address is required")
        return _call(p12.get_student, email=email)

    def find_student(self, req: AgentRequest) -> dict:
        name = require(req.params, "name").strip().lower()
        everyone = _call(p12.list_students)
        hits = [s for s in everyone["students"] if name in s["name"].lower()]
        if not hits:
            raise AgentFailure("not_found", f"no student whose name contains {name!r}",
                               status="not_found")
        if len(hits) == 1:   # expand to the full record (privacy filter applies)
            return _call(p12.get_student, email=hits[0]["email"])
        return {"count": len(hits), "students": hits,
                "privacy_redacted": everyone.get("privacy_redacted", False)}

    def list_courses(self, req: AgentRequest) -> dict:
        return _call(p12.list_courses)

    def get_course(self, req: AgentRequest) -> dict:
        code = require(req.params, "course_code").upper().replace(" ", "")
        if not COURSE_RE.match(code):
            raise AgentFailure("invalid_input", f"{code!r} is not a course code")
        for c in _call(p12.list_courses)["courses"]:
            if c["course_code"].upper() == code:
                return {"course": c}
        raise AgentFailure("not_found", f"no course with code {code}", status="not_found")

    def course_roster(self, req: AgentRequest) -> dict:
        code = require(req.params, "course_code").upper().replace(" ", "")
        if not COURSE_RE.match(code):
            raise AgentFailure("invalid_input", f"{code!r} is not a course code")
        return _call(p12.course_roster, course_code=code)

    def verify_references(self, req: AgentRequest) -> dict:
        """Check course codes / emails (usually produced by the code path) against the DB."""
        codes = [str(c).upper() for c in req.params.get("course_codes", [])][:20]
        emails = [str(e).lower() for e in req.params.get("emails", [])][:20]
        if not codes and not emails:
            raise AgentFailure("missing_parameter", "no course codes or emails to verify")
        known_courses = {c["course_code"].upper(): c["course_name"]
                         for c in _call(p12.list_courses)["courses"]}
        known_emails = {s["email"].lower(): s["name"]
                        for s in _call(p12.list_students)["students"]}
        courses = [{"course_code": c, "exists": c in known_courses,
                    "course_name": known_courses.get(c)} for c in codes]
        students = [{"email": e, "exists": e in known_emails, "name": known_emails.get(e)}
                    for e in emails]
        missing = [x["course_code"] for x in courses if not x["exists"]] + \
                  [x["email"] for x in students if not x["exists"]]
        return {"courses": courses, "students": students, "missing": missing,
                "all_found": not missing}
