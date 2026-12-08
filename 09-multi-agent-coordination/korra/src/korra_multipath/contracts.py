"""
Filename: contracts.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14 (Korra: Multi-Path Processing Architecture)

The SHARED CONTRACT used by every path. All three agents take an AgentRequest
and return an AgentResult, and every request ends with one MultiPathResponse.
Because the formats are identical across paths, the router can send a request
to any path and the assembler can combine results without path-specific code
(like the common register-file interface that every datapath reads and writes).

    AgentRequest       what a path is asked to do        (input contract)
    AgentResult        what a path returns               (output contract)
    AgentError         how a path reports a failure      (error contract)
    RouteDecision      what the Decision/Routing agent chose, and why
    MultiPathResponse  the single final response for every request

The JSON Schemas of these models are exported to contracts/ with
`korra-mp export-schemas`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------- vocabularies
PathName = Literal["database", "code", "decision"]
Route = Literal["database", "code", "combined", "unsupported", "ambiguous"]
ResultStatus = Literal["success", "not_found", "refused", "error"]
FinalStatus = Literal["answered", "refused", "needs_clarification", "error"]

ErrorCode = Literal[
    # input / context
    "invalid_context", "invalid_input", "invalid_operation", "missing_parameter",
    # database path
    "tool_failure", "not_found", "privacy",
    # code path
    "file_not_found", "path_not_allowed", "unsupported_file_type", "file_too_large",
    "syntax_error", "tool_unavailable",
    # routing / policy
    "write_not_permitted", "out_of_scope", "prompt_injection", "credentials",
    "missing_detail", "dependency_failed",
]

DB_OPERATIONS = ("list_students", "get_student", "find_student", "list_courses",
                 "get_course", "course_roster", "verify_references")
CODE_OPERATIONS = ("analyze_python", "file_statistics", "analyze_file", "extract_references")


class CallerContext(BaseModel):
    """Who is asking. Validated by Project 12's RuntimeContext before routing."""
    model_config = {"extra": "forbid"}
    user_name: str = "Guest"
    user_role: Literal["student", "instructor"]
    user_email: str | None = None


class AgentRequest(BaseModel):
    """INPUT contract: identical for every path."""
    model_config = {"extra": "forbid"}
    request_id: str
    step: int = Field(ge=0, description="Position of this step in the route plan")
    path: PathName
    operation: str
    params: dict[str, Any] = Field(default_factory=dict)
    depends_on: int | None = Field(default=None,
                                   description="Step whose result supplies this step's input")
    caller: CallerContext


class AgentError(BaseModel):
    """ERROR contract: identical for every path. Never contains secrets or stack traces."""
    code: ErrorCode
    message: str = Field(max_length=300)


class AgentResult(BaseModel):
    """OUTPUT contract: identical for every path."""
    request_id: str
    step: int
    path: PathName
    operation: str
    status: ResultStatus
    data: dict[str, Any] = Field(default_factory=dict)
    error: AgentError | None = None
    elapsed_ms: float = 0.0
    reused_component: str = Field(default="",
                                  description="Earlier Korra component this step called")


class PlanStep(BaseModel):
    path: Literal["database", "code"]
    operation: str
    params: dict[str, Any] = Field(default_factory=dict)
    depends_on: int | None = None


class RouteDecision(BaseModel):
    """What the Decision/Routing agent selected (the 'control signals')."""
    request_id: str
    route: Route
    rule: str = Field(description="Name of the routing rule that fired")
    scores: dict[str, int] = Field(default_factory=dict)
    operands: dict[str, Any] = Field(default_factory=dict,
                                     description="Values decoded from the request")
    plan: list[PlanStep] = Field(default_factory=list)
    reason_code: ErrorCode | None = None
    clarification: str = ""


class MultiPathResponse(BaseModel):
    """FINAL response contract: every request, on every route, ends with exactly this."""
    request_id: str
    route: Route
    status: FinalStatus
    answer: str = Field(max_length=3000)
    paths_used: list[str] = Field(default_factory=list)
    results: list[AgentResult] = Field(default_factory=list)
    reason_code: ErrorCode | None = None
    routing: dict[str, Any] = Field(default_factory=dict)
    guard_flags: list[str] = Field(default_factory=list)
