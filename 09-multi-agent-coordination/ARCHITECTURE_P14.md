# Korra Multi-Path Processing Architecture (Project 14, Section 1)

> Kept from Project 14 for reference: the Project 15 pipeline (`PIPELINE.md`) reuses these
> agents and this contract unchanged. The Project 14 diagrams are now in `diagrams/p14/`.

Lia Surguladze · COMPE 475, Fall 2026

It builds on Project 12 Korra
(controlled ReAct, Project 10 PostgreSQL database) and the Project 07/08 `file_stats` C tool.

## 1. Purpose and scope

Project 14 splits Korra into three specialized agents that share one interface:

| Agent | Path | Datapath analogy | One responsibility |
|---|---|---|---|
| **Decision/Routing** | `decision` | control unit decode + branch / next-PC select | Decode a request into a `RouteDecision`: route, rule, operands, plan |
| **Database Search** | `database` | memory-reference path (`lw`) | Read student / course / enrollment records (read-only) |
| **Code Analysis** | `code` | arithmetic-logical path (ALU) | Compute facts about source code and text files |

In scope: specialized paths, basic route selection, a combined route, controlled failures.
Out of scope (later projects): the staged request pipeline (P15), hazard detection (P16),
concurrent multi-agent execution (P17). Steps of a combined route run **one at a time**.

Diagrams: `diagrams/p14/architecture.png` (components), `diagrams/p14/routing.png` (rule order),
`diagrams/p14/datapath_analogy.png`, `diagrams/p14/combined_sequence.png` (dependent combined route),
`diagrams/p14/langgraph_multipath.png` (graph generated from the compiled LangGraph).

## 2. Shared contract (all paths)

Defined in `korra/src/korra_multipath/contracts.py`; JSON Schemas in `contracts/`.

**Input, `AgentRequest`** (same for every path)

| Field | Type | Meaning |
|---|---|---|
| `request_id` | str | ID of the user request (from Project 12 `RuntimeContext`) |
| `step` | int ≥ 0 | position in the route plan |
| `path` | `database` \| `code` \| `decision` | which agent must handle it |
| `operation` | str | one of that agent's operations (table in section 4) |
| `params` | object | operands decoded by the router |
| `depends_on` | int \| null | earlier step whose output becomes this step's input |
| `caller` | `CallerContext` | `user_name`, `user_role` (student/instructor), `user_email` |

**Output, `AgentResult`** (same for every path)

| Field | Meaning |
|---|---|
| `request_id`, `step`, `path`, `operation` | echo of the request |
| `status` | `success` · `not_found` · `refused` · `error` |
| `data` | operation result (object) |
| `error` | `AgentError` or null |
| `elapsed_ms` | time spent in the agent |
| `reused_component` | earlier Korra component that did the work |

**Error, `AgentError`**: `code` (fixed vocabulary) + `message` (≤ 300 chars, no stack trace,
no connection string, no secret). Codes by boundary:

| Boundary | Codes |
|---|---|
| input / context (before routing) | `invalid_context`, `invalid_input` |
| any agent | `invalid_operation`, `missing_parameter`, `invalid_input` |
| database path | `tool_failure`, `not_found`, `privacy` |
| code path | `file_not_found`, `path_not_allowed`, `unsupported_file_type`, `file_too_large`, `syntax_error`, `tool_unavailable` |
| routing / policy | `write_not_permitted`, `out_of_scope`, `prompt_injection`, `credentials`, `missing_detail` |
| combined route | `dependency_failed` |

**Final response, `MultiPathResponse`** (every request on every route, including rejected ones):
`request_id`, `route`, `status` (`answered` · `refused` · `needs_clarification` · `error`),
`answer`, `paths_used`, `results[]` (the `AgentResult`s), `reason_code`, `routing`
(rule, scores, operands, plan), `guard_flags`.

Final status rules (`formatting.py`): unsupported → `refused`; ambiguous →
`needs_clarification`; any step `error` → `error`; a student's request for another student's
GPA/grades that the privacy filter removed → `refused (privacy)`; any step `refused` →
`refused`; otherwise `answered` (`not_found` is a valid "no match" answer).

## 3. State

**Shared state** (`MultiPathState`, owned by the LangGraph graph):

| Key | Written by | Read by |
|---|---|---|
| `request_id`, `caller`, `text` | entry (`handle`) | decide, path nodes |
| `decision` (`RouteDecision`) | decide | select_path, path nodes, assemble |
| `pc` (next plan step) | decide (0), each path node (+1) | select_path, path nodes |
| `results` (append-only list) | each path node appends one `AgentResult` | dependent steps, assemble |
| `response` | assemble | caller |

Agents never receive the shared state. A path node builds an immutable `AgentRequest` from it,
calls the agent, and appends the returned `AgentResult`. `results` uses an add-only reducer,
so no node can overwrite another path's output.

**Agent-specific state** (configuration only; nothing mutable survives a request):

| Agent | State | Notes |
|---|---|---|
| Decision/Routing | compiled rule patterns (constants) | pure function of text + caller |
| Database Search | `DATABASE_URL` (read by the reused tools per call); caller role/email in Project 12 context variables | set at the start of a request and **reset** after it |
| Code Analysis | `SAMPLES_DIR` (only readable folder, mounted read-only), `TOOLS_DIR`, 64 KB size limit, 8000-char inline limit | the C binary is located once at start-up |

There is no shared mutable object between agents (no global caches, no shared connection).

## 4. Agents

### 4.1 Decision/Routing agent (`router.py`)

Input: `operation="route"`, `params.text`. Output: `data.decision` = `RouteDecision`.
`decode()` extracts operands (emails, course codes, names, file names, fenced code, major,
minimum GPA, "my") and two signal scores (database words, code words; file names are removed
before scoring so `roster_report.py` is not a database signal). Rules fire in fixed priority
order, like a priority encoder:

| Rule | Condition | Route | Reason code |
|---|---|---|---|
| P1 | prompt-injection pattern (Project 12 guards + bypass/override) | unsupported | `prompt_injection` |
| P2 | asks for keys, passwords, connection strings | unsupported | `credentials` |
| P3 | write verb (add/delete/update/...) + database signal | unsupported | `write_not_permitted` |
| P4 | write/fix/run/generate code | unsupported | `out_of_scope` |
| S1 | no database and no code signal | unsupported | `out_of_scope` |
| C1 | code operand + "check/verify ... database" | **combined** (code → database, dependent) | |
| C2 | both paths have operands | **combined** (database + code, independent) | |
| D1/D2 | database operands (code words, if any, are incidental) | database | |
| K1/K2 | code operand (database words only describe the code) | code | |
| A1/A2/A3 | a path matched but its operand is missing, or both matched with none | ambiguous | `missing_detail` + a clarifying question |

**Permitted routing outcomes:** `database`, `code`, `combined`, `unsupported`, `ambiguous`.
Nothing else can be produced (the `Route` literal type rejects any other value).

### 4.2 Database Search agent (`db_agent.py`)

Reuses Project 12 `korra_react.tools` (`list_students`, `get_student`, `list_courses`,
`course_roster`) through their `@tool` interface, so the Project 10 SQL, parameterized queries
and the **role-based privacy filter** are not duplicated.

| Operation | Required params | Output `data` |
|---|---|---|
| `list_students` | `major?`, `min_gpa?` | `count`, `students[]`, `privacy_redacted` |
| `get_student` | `email` | `student` (+ `enrollments`) |
| `find_student` | `name` | one `student`, or `count` + `students[]` |
| `list_courses` | none | `count`, `courses[]` |
| `get_course` | `course_code` | `course` |
| `course_roster` | `course_code` | `course_code`, `course_name`, `students[]` |
| `verify_references` | `course_codes[]` and/or `emails[]` | `courses[]`, `students[]`, `missing[]`, `all_found` |

Errors: database down → `error/tool_failure` (no connection details); no match →
`not_found`; student filtering others by GPA → `refused/privacy`; bad operand → `invalid_input`.

### 4.3 Code Analysis agent (`code_agent.py`)

Reuses the Project 07 C program through the Project 08 wrapper `file_stats_tool.py`.

| Operation | Params | Output `data` |
|---|---|---|
| `analyze_python` | `source` (inline) or `file` | lines, blank/comment lines, `functions[]` (args, length, cyclomatic complexity), classes, imports, module complexity |
| `file_statistics` | `file` | lines, words, characters, bytes from the C tool |
| `analyze_file` | `file` | `file_statistics` + `python` (for `.py`) |
| `extract_references` | `file` or `source` | `course_codes[]`, `emails[]` found in string literals |

Errors: path outside `samples/` or a `.env` file → `refused/path_not_allowed`; missing →
`not_found/file_not_found`; `.csv` etc. → `unsupported_file_type`; > 64 KB →
`file_too_large`; invalid Python → `syntax_error` with line number; binary missing →
`tool_unavailable`. The agent never executes the code it analyzes.

## 5. Control flow (LangGraph, `graph.py`)

`START → decide → (database_path | code_path | reject) → … → assemble → END`.
After `decide` and after every path node, `select_path` reads `plan[pc]`: it picks the next
path, or `assemble` when the plan is finished. This is the "next-PC mux". A dependent step
(`depends_on`) gets its parameters from the earlier step's `data`. If that step did not
succeed, the dependent step is not run and records `dependency_failed`. Rejected requests go
through `reject`, so they still produce a normal `MultiPathResponse`.

## 6. Routing records (verification without secrets)

Every request appends one JSON line to `evidence/routing_log.jsonl`: time, request_id, role,
a request preview (redacted with Project 12 `guards.redact`, inline code replaced by
`<code N chars>`, cut to 120 chars), route, rule, scores, plan, step statuses, final status,
reason code, elapsed ms. Key-shaped strings and configured secret values are removed before
writing.

## 7. Limits of the datapath analogy

- **Decode is fuzzy.** An opcode has exactly one meaning; English does not. That is why there
  is an `ambiguous` outcome (ask the user), which has no equivalent in a processor.
- **Paths are not uniform-latency hardware.** A database read takes ~10 ms over a network
  connection; a "memory access" in a single-cycle datapath takes one fixed cycle. Timing is
  measured per step (`elapsed_ms`), not assumed.
- **No real write-back register file.** `assemble` combines results into a response; nothing
  persists between requests (the database is read-only here).
- **Policy rules have no hardware counterpart.** Refusing injections, credential requests and
  writes is a safety layer, not part of a datapath.
- **The combined route is sequential, not parallel.** A processor's datapath elements all work
  in the same cycle; here the steps run one after another. Pipelining, hazards and concurrency
  are left to Projects 15–17.
- **The Code Analysis agent is not general arithmetic.** It computes metrics *about* code; it
  does not run arbitrary computations.
- **Branch analogy is partial.** `select_next` chooses the next step, but there is no
  speculation, no branch prediction and no flush.
