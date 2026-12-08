"""
Filename: contracts.py
Author: Lia Surguladze
Course: COMPE 475, Fall 2026 - Project 15 (Korra: Request Pipeline Implementation)
        Project 16 adds: path_epoch, HazardEvent, hazard trace fields, "redirected"/"cancelled"

STAGE CONTRACTS of the Korra request pipeline.

Every request moves through five stages, in this fixed order:

    S1 INTAKE  ->  S2 CLASSIFY  ->  S3 DISPATCH  ->  S4 PROCESS  ->  S5 SYNTHESIZE
     (like IF)      (like ID)        (issue)          (like EX/MEM)    (like WB)

Between two stages there is exactly one record type. A stage only accepts the
record type of the stage before it, and the record is validated (pydantic)
before the stage does any work. This is the software version of a pipeline
register: it carries the request's identity, its data, and its "control
signals" (route, plan) to the next stage.

    IntakeRecord     S1 -> S2   validated caller + normalized request text
    ClassifyRecord   S2 -> S3   RouteDecision from the Decision/Routing agent
    DispatchRecord   S3 -> S4   work items (one AgentRequest per plan step) + resource claims
    ProcessRecord    S4 -> S5   AgentResults (one per work item, write-once) + resource waits
    PipelineResponse S5 -> out  the single final response (MultiPathResponse + pipeline trace)

Errors are never raised across a stage boundary. A stage that fails returns a
StageFailure inside the record; later stages see `failed_stage` and pass the
record through without doing work (a "bubble"), and S5 turns it into a
controlled final response.

The JSON Schemas are exported with `korra-pipe export-schemas`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from korra_multipath.contracts import (AgentRequest, AgentResult, CallerContext, ErrorCode,
                                       RouteDecision)

# ---------------------------------------------------------------- identifiers
STAGES = ("intake", "classify", "dispatch", "process", "synthesize")
StageName = Literal["intake", "classify", "dispatch", "process", "synthesize"]
STAGE_ID = {"intake": "S1", "classify": "S2", "dispatch": "S3", "process": "S4",
            "synthesize": "S5"}

# Request ids: "Q-<seq>-<8 hex>" (seq = admission order, used by the in-order output buffer)
# Stage-instance ids: "<request_id>/S<n>"            e.g. Q-003-1a2b3c4d/S4
# Work-item ids:      "<request_id>/S4/w<step>"      e.g. Q-003-1a2b3c4d/S4/w1

StageStatus = Literal["pending", "running", "done", "skipped", "failed"]

RequestStatus = Literal[
    "received",      # admitted to the pipeline (has a request id and sequence number)
    "validated",     # S1 done
    "classified",    # S2 done
    "dispatched",    # S3 done: work items issued
    "processed",     # S4 done: every work item has a result (or a controlled failure)
    "completed",     # S5 done: final response written exactly once
    "rejected",      # stopped by S1/S2 (invalid input, unsupported, ambiguous); still completed by S5
    "failed",        # a stage failed or timed out; still completed by S5 with an error response
    "redirected",    # P16 control hazard: the request was amended in flight; its old path was
                     #     flushed and it is classified again (new path_epoch)
    "cancelled",     # P16 control hazard: the caller cancelled it; in-flight work was flushed
]

PipelineErrorCode = Literal[
    ErrorCode,
    "stage_failure",       # a stage raised unexpectedly (caught at the stage boundary)
    "stage_timeout",       # a stage or work item did not finish within its time limit
    "invalid_stage_input", # a record failed validation at a stage boundary
    "duplicate_dispatch",  # a work item was dispatched twice (rejected by the supervisor)
    "duplicate_request",   # the same request id was submitted twice
    "pipeline_busy",       # admission queue full and the policy is "reject"
    "cancelled",           # P16: the caller cancelled the request in flight
    "decision_failed",     # P16: the routing decision failed and the retry budget ran out
]

FinalStatus = Literal["answered", "refused", "needs_clarification", "error", "incomplete",
                      "cancelled"]

# Shared resources (structural conflicts are counted per resource)
ResourceName = Literal["student_db", "file_stats_tool", "samples_store", "routing_log"]


class StageFailure(BaseModel):
    stage: StageName
    code: PipelineErrorCode
    message: str = Field(max_length=300)


class StageEvent(BaseModel):
    """One row of the stage trace (the pipeline timing diagram is drawn from these)."""
    request_id: str
    stage_instance: str                     # e.g. Q-003-1a2b3c4d/S2
    stage: StageName
    status: StageStatus
    start_ms: float                         # ms since the batch started
    end_ms: float
    note: str = ""


class ResourceWait(BaseModel):
    """A structural conflict: a work item had to wait for a shared resource."""
    request_id: str
    work_item: str
    resource: ResourceName
    waited_ms: float
    holder: str | None = None               # work item that held the resource when we asked


# ---------------------------------------------------------------- Project 16: hazards
HazardClass = Literal["structural", "data", "control"]
HazardKind = Literal[
    "resource_busy",         # structural: a shared resource is at capacity when an item asks for it
    "raw_pending_producer",  # data: a consumer needs a producer's result that is not available yet
    "producer_failed",       # data: the producer finished without a valid value
    "route_unresolved",      # control: no valid path yet (ambiguous request, or decision failed)
    "decision_failed",       # control: the Decision/Routing agent failed (transient)
    "route_changed",         # control: the request was amended in flight -> current path is stale
    "request_cancelled",     # control: the caller cancelled the request in flight
    "stale_result",          # control: a result from an old path reached a guard
    "task_timeout",          # control (P17): an agent task did not commit before its deadline
]
Resolution = Literal[
    "stall",                 # wait until the hazard clears (structural: oldest request first)
    "forward",               # data: producer result bypassed straight to the consumer
    "stall_then_forward",    # data: wait for the producer, then forward its result
    "stall_until_commit",    # data, forwarding off: wait until the producer result is committed
    "squash_consumer",       # data: the consumer is not run (dependency_failed)
    "no_dispatch",           # control: nothing is issued on a guess (bubble + clarification)
    "retry",                 # control: decision retried and succeeded
    "retry_exhausted",       # control: retries used up -> controlled failure
    "reroute",               # control: amended before any work was issued (no flush needed)
    "flush_reroute",         # control: stale-path work flushed, request classified again
    "flush_cancel",          # control: in-flight work flushed, request ends "cancelled"
    "discard",               # control: a stale result was dropped before synthesis
    "timeout_release",       # structural/data: gave up waiting; resources/dependents released
    "pending",               # detected, not resolved yet
]
HAZARD_PRIORITY = {"control": 1, "data": 2, "structural": 3}   # 1 = checked/served first


class HazardEvent(BaseModel):
    """One detected hazard: the condition, when it was seen, and how it was resolved."""
    hazard_id: str                          # H-<n>, unique per batch
    hazard_class: HazardClass
    kind: HazardKind
    priority: int                           # control 1 > data 2 > structural 3
    request_id: str
    stage: StageName | Literal["coordinate"]   # P17: "coordinate" = the multi-agent coordinator
    epoch: int = 0                          # path epoch of the work that saw the hazard
    work_item: str | None = None
    resource: str | None = None
    other: str | None = None                # holder / producer / old path, depending on kind
    detected_ms: float
    resolved_ms: float | None = None
    resolution: Resolution = "pending"
    cost_ms: float = 0.0                    # stall time or wasted (flushed) work time
    note: str = ""


class Envelope(BaseModel):
    """Fields every interstage record carries (request identity + control state)."""
    model_config = {"extra": "forbid"}
    request_id: str
    seq: int = Field(ge=0, description="admission order (in-order output buffer key)")
    caller: CallerContext | None = None
    failed_stage: StageFailure | None = None
    rejected: bool = False                  # S1/S2 decided no agent work is needed
    path_epoch: int = 0                     # P16: which version of the route this record carries


class IntakeRecord(Envelope):
    """S1 -> S2. The request was validated (Project 12 rules) and normalized."""
    text: str = ""
    request_preview: str = ""               # redacted, short: safe for logs


class ClassifyRecord(IntakeRecord):
    """S2 -> S3. The Decision/Routing agent's RouteDecision (control signals)."""
    decision: RouteDecision | None = None


class WorkItem(BaseModel):
    """One unit of agent work issued by the supervisor."""
    work_item_id: str
    agent_request: AgentRequest
    resources: list[ResourceName]           # claimed in this fixed order (no deadlock)
    depends_on_item: str | None = None      # data dependency inside one request


class DispatchRecord(ClassifyRecord):
    """S3 -> S4. Work items issued exactly once each."""
    work_items: list[WorkItem] = Field(default_factory=list)


class ProcessRecord(DispatchRecord):
    """S4 -> S5. One AgentResult per work item, in plan-step order."""
    results: list[AgentResult] = Field(default_factory=list)
    resource_waits: list[ResourceWait] = Field(default_factory=list)
    result_items: list[str] = Field(default_factory=list)   # P16: work item id per result
                                                            # (S5 stale-path guard checks the epoch)


class PipelineTrace(BaseModel):
    request_status: RequestStatus
    status_history: list[str]               # every RequestStatus transition, in order
    stages: list[StageEvent]
    resource_waits: list[ResourceWait] = Field(default_factory=list)
    failed_stage: StageFailure | None = None
    latency_ms: float = 0.0                 # admission -> completion
    mode: Literal["sequential", "overlapped"] = "sequential"
    path_epoch: int = 0                     # P16: final path epoch (0 = never redirected)
    hazards: list[HazardEvent] = Field(default_factory=list)
    squashed_items: list[str] = Field(default_factory=list)


class PipelineResponse(BaseModel):
    """FINAL response: every admitted request ends with exactly one of these."""
    request_id: str
    seq: int
    route: Literal["database", "code", "combined", "unsupported", "ambiguous"]
    status: FinalStatus
    answer: str = Field(max_length=3000)
    reason_code: PipelineErrorCode | None = None
    paths_used: list[str] = Field(default_factory=list)
    results: list[AgentResult] = Field(default_factory=list)
    routing: dict[str, Any] = Field(default_factory=dict)
    guard_flags: list[str] = Field(default_factory=list)
    pipeline: PipelineTrace
