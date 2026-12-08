"""
Filename: contracts.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 17 (Korra: Multi-Agent Coordination)

Records used by the multi-agent coordinator. Like the Project 15/16 stage records,
every message between the coordinator and the agent workers is a validated
pydantic model, so a worker can never hand the coordinator a malformed result.

    TaskSpec        one node of the task graph (what to run, on which agent,
                    which tasks it depends on, which shared resources it claims)
    TaskMessage     coordinator -> worker   "run this task, attempt k"
    ResultMessage   worker -> coordinator   "task t, attempt k ended like this"
    TaskRecord      the coordinator's row for one task (state, owner, times).
                    ONLY the coordinator thread writes these rows.
    CoordEvent      one line of the coordination trace (evidence)
    JobAggregate    the single final, deterministic result of a job

Task ids are deterministic: q<question>.s<plan step>, for example q03.s1 is step 1
of question 3. The join node is "join". So the same job always has the same ids.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from korra_multipath.contracts import AgentResult, CallerContext, RouteDecision

TaskState = Literal["pending", "ready", "running", "succeeded", "failed", "timed_out",
                    "cancelled", "skipped"]
TERMINAL = ("succeeded", "failed", "timed_out", "cancelled", "skipped")

# Legal task state transitions. The coordinator refuses anything else.
#   pending -> ready      every producer committed
#   ready   -> running    dispatched to a free worker
#   running -> ready      transient failure, retry (attempt + 1)
#   running -> succeeded | failed | timed_out | cancelled
#   pending/ready -> skipped    a producer failed (failure isolation)
#   pending/ready -> cancelled  job cancelled before the task started
ALLOWED: dict[str, tuple[str, ...]] = {
    "pending": ("ready", "skipped", "cancelled"),
    "ready": ("running", "skipped", "cancelled"),
    "running": ("ready", "succeeded", "failed", "timed_out", "cancelled"),
    "succeeded": (), "failed": (), "timed_out": (), "cancelled": (), "skipped": (),
}

FailurePolicy = Literal["isolate", "fail_fast"]


class TaskSpec(BaseModel):
    model_config = {"extra": "forbid"}
    task_id: str
    question: int = Field(ge=0)
    step: int = Field(ge=0)
    agent: Literal["database", "code"]
    operation: str
    params: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list,
                                  description="tasks that must COMMIT before this one is ready")
    input_from: str | None = Field(default=None,
                                   description="producer whose result supplies this task's operands")
    resources: list[str] = Field(default_factory=list)
    est_ms: float = 0.0
    rank_ms: float = 0.0          # bottom level: longest estimated path from here to the join
    level: int = 0                # longest dependency chain above this task (0 = no producer)


class QuestionPlan(BaseModel):
    index: int
    text: str
    decision: RouteDecision
    task_ids: list[str] = Field(default_factory=list)


class TaskMessage(BaseModel):
    model_config = {"extra": "forbid"}
    task_id: str
    attempt: int = Field(ge=1)
    params: dict[str, Any]
    dispatch_seq: int = Field(ge=0)


class ResultMessage(BaseModel):
    model_config = {"extra": "forbid"}
    task_id: str
    attempt: int = Field(ge=1)
    worker: str
    outcome: Literal["result", "cancelled", "resource_timeout", "rejected_late"]
    result: AgentResult | None = None
    started_ms: float = 0.0
    claimed_ms: float | None = None
    released_ms: float | None = None
    finished_ms: float = 0.0
    waited_ms: float = 0.0
    note: str = ""
    dispatch_seq: int = 0
    commit_version: int | None = None


class TaskRecord(BaseModel):
    task_id: str
    state: TaskState = "pending"
    history: list[str] = Field(default_factory=lambda: ["pending"])
    owner: str | None = None              # worker that holds / held the task
    attempt: int = 0
    ready_ms: float | None = None
    dispatched_ms: float | None = None
    started_ms: float | None = None
    claimed_ms: float | None = None
    released_ms: float | None = None
    finished_ms: float | None = None
    committed_ms: float | None = None
    deadline_ms: float | None = None
    waited_ms: float = 0.0
    result: AgentResult | None = None
    commit_version: int | None = None     # blackboard version written by this task's commit
    error_code: str | None = None
    note: str = ""


class CoordEvent(BaseModel):
    n: int
    t_ms: float
    kind: str
    task_id: str | None = None
    worker: str | None = None
    attempt: int | None = None
    detail: str = ""


class JobAggregate(BaseModel):
    job_id: str
    status: Literal["complete", "partial", "cancelled"]
    answers: list[dict[str, Any]]
    tasks: dict[str, str]                 # task_id -> terminal state (sorted)
    failed: list[str]
    timed_out: list[str]
    skipped: list[str]
    cancelled: list[str]
    shared_state: dict[str, Any]          # blackboard snapshot (facts + counters)
    digest: str = ""                      # sha256 of everything above (no timing)


class CallerSpec(CallerContext):
    pass
