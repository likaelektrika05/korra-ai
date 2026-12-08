# Korra: an AI agent built step by step

**Lia Surguladze** · COMPE 475 Computer Architecture · San Diego State University · Fall 2026

Korra is an AI agent I built over the semester. It started as a simple chatbot and grew, one project at a time, into a team of agents that use tools, remember conversations in a database, ask a human before risky actions, follow a tested behavior policy, and work in parallel like the parts of a processor.

Each folder is one stage. Every stage runs in Docker and has its own README with setup steps and evidence.

![Korra coordinator running tasks on parallel agent workers](09-multi-agent-coordination/diagrams/p17/coordinator.png)

## Timeline

| # | Stage | Project | Date | What I added |
|---|---|---|---|---|
| 01 | [Chatbot](01-chatbot) | 06 | Oct 2026 | LangGraph + Google Gemini chat loop, Docker image with no secrets inside |
| 02 | [Tools + C extension](02-tools-c-extension) | 07, 08 | Oct 2026 | Web search tool and my own **C program** (file statistics, 28 unit tests) called by the agent; two-stage Docker build |
| 03 | MCP server + chat UI *(uploading soon)* | 09 | Oct 2026 | GitHub MCP server (28 tools), web chat UI, backend and frontend in Docker Compose |
| 04 | [Persistence and streaming](04-persistence-and-streaming) | 10 | Oct 2026 | Memory that survives restarts (SQLite, then PostgreSQL), thread IDs, token streaming, database tools on their own graph nodes |
| 05 | [Human in the loop](05-human-in-the-loop) | 11 | Oct 2026 | Agent pauses before writing to the database; a reviewer approves, rejects, or revises; exactly-once writes; audit log |
| 06 | [System prompts](06-system-prompts) | 12 | Oct 2026 | Behavior policy, validated prompt templates, controlled ReAct loop, privacy rules, prompt-injection defense; **21/21 behavior tests pass** |
| 07 | [Multi-path + request pipeline](07-multi-path-and-pipeline) | 14, 15 | Nov 2026 | Three specialized agents (router, database, code analysis) behind one contract; five-stage pipeline (intake → classify → dispatch → process → synthesize), sequential vs. overlapped runs |
| 08 | [Hazard detection](08-hazard-detection) | 16 | Nov 2026 | Data, structural and control hazards between overlapped requests detected and resolved (stall, forward, flush); **22/22 hazard tests pass** |
| 09 | [Multi-agent coordination](09-multi-agent-coordination) | 17 | Nov 2026 | Jobs split into a task graph and run on N agent workers; shared-state locking and atomic commits; **2.97× speedup at N=4**, 20/20 scenarios pass |
| 10 | [Final presentation](10-final-presentation) | 18 | Dec 2026 | Korra mapped to a processor: what matches, where the analogy breaks, live demo, one measurement |

## Skills shown

- **AI agents:** LangGraph, ReAct loops, tool calling, MCP, multi-agent coordination, human-in-the-loop, prompt design and testing
- **Computer architecture ideas in software:** pipelining, hazards (stall / forward / flush), parallel workers, speedup and its limits
- **Languages:** Python, C, SQL, TypeScript (UI config)
- **Systems:** Docker and Docker Compose, PostgreSQL, SQLite
- **Safety:** secrets kept out of code and images, role-based privacy, input validation, audit logging

## Run any stage

Each stage needs its own `.env` file (copy `.env.example` and add your API key). Then follow the README in that folder. Most stages run with:

```
docker compose up
```

> All student records in these projects are made-up test data.
