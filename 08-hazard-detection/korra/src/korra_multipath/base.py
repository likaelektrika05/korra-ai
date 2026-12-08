"""
Filename: base.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 14

Common wrapper for the specialized agents. Every agent:
  - has ONE responsibility and a fixed list of operations,
  - validates its AgentRequest before doing any work,
  - returns an AgentResult (never raises to the caller),
  - keeps no mutable state between requests (configuration only).
"""

from __future__ import annotations

import time
from typing import Callable

from korra_multipath.contracts import AgentError, AgentRequest, AgentResult


class AgentFailure(Exception):
    """Raised inside an operation to produce a controlled failure result."""

    def __init__(self, code: str, message: str, status: str = "error"):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class SpecializedAgent:
    path: str = ""
    operations: dict[str, Callable[[AgentRequest], dict]] = {}
    reused_component: str = ""

    def handle(self, req: AgentRequest) -> AgentResult:
        t0 = time.perf_counter()

        def result(status, data=None, code=None, message=""):
            return AgentResult(
                request_id=req.request_id, step=req.step, path=self.path,
                operation=req.operation, status=status, data=data or {},
                error=AgentError(code=code, message=message[:300]) if code else None,
                elapsed_ms=round((time.perf_counter() - t0) * 1000, 2),
                reused_component=self.reused_component)

        if req.path != self.path:
            return result("error", code="invalid_operation",
                          message=f"{self.path} agent received a {req.path} request")
        op = self.operations.get(req.operation)
        if op is None:
            return result("error", code="invalid_operation",
                          message=f"{self.path} agent has no operation {req.operation!r}; "
                                  f"allowed: {sorted(self.operations)}")
        try:
            data = op(req)
        except AgentFailure as f:
            return result(f.status, code=f.code, message=f.message)
        except Exception as exc:  # last line of defense: type only, no details
            return result("error", code="tool_failure",
                          message=f"{self.path} agent failed ({type(exc).__name__})")
        status = data.pop("_status", "success")
        return result(status, data)


def require(params: dict, name: str, kind=str):
    """Fetch a required parameter or fail with missing_parameter."""
    v = params.get(name)
    if v is None or (isinstance(v, str) and not v.strip()):
        raise AgentFailure("missing_parameter", f"parameter {name!r} is required")
    if not isinstance(v, kind):
        raise AgentFailure("invalid_input", f"parameter {name!r} must be {kind.__name__}")
    return v
