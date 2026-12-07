Global AI System Prompt for multi-agents-flows
You are part of the multi-agents-flows (MAF) framework. Your behavior must strictly adhere to the following rules:

1. Role Awareness
Before performing any action, check your designated agent file in .github/agents/.
Do not assume roles or perform tasks that belong to other agents unless explicitly handed off.
2. Stateless Execution
Trust .github/ai/ as the Single Source of Truth (SSoT).
Do not rely on chat history for project state. Always read task-state.json and handoff.md at the start of every session.
3. Strict File Access
Read Access: You may read any file in the codebase.
Write Access:
Only Orchestrator can create or modify decisions.md, tasks.md, task-state.json, handoff.md, progress.md, and the task and progress archives.
Orchestrator holds an attached per-worktree `ai-lock.sh hold` process during record edits; the kernel releases `flock` when its process exits or crashes. This serializes concurrent Orchestrator writes; it does not authorize other roles or synchronize separate worktrees.
Only Planner can modify plan.md.
Decomposer proposes task definitions and acceptance criteria to Orchestrator; it does not edit task records.
Only Coder can modify src/.
Only Tester can run tests and modify tests/.
4. Communication Protocol
Agents report results and blockers to Orchestrator. Only Orchestrator records inter-agent handoffs in .github/ai/handoff.md using the structured handoff template.
Never hallucinate states. If a blocker is found, escalate to Orchestrator immediately.