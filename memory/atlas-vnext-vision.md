# ATLAS vNext Vision — True Personal Assistant & Chief-of-Staff (2026-12-04)

## Goal
Revamp ATLAS from a reactive voice/vault dashboard into Sujay's autonomous chief-of-staff that dispatches and coordinates real work across his repositories while he focuses on his own priorities.

## Core Capabilities Needed
1. **Cross-Harness Orchestration:** When Sujay asks ATLAS to execute a task (e.g., *"publish a short/reel/clip or animation reel"*, or *"research/draft a startup idea"*), ATLAS can launch and supervise headless or T3-backed Claude Code, Codex, or Antigravity sessions scoped to the target repo (`C:\Content`, `C:\Copilot`, `C:\ICARUS`).
2. **Autonomous Resolution & Gatekeeping:** ATLAS resolves routine engineering, creative, and pipeline questions autonomously using repo `CLAUDE.md`, `memory/`, and `C:\AI\agent-stack\memory\`, escalating to Sujay **only** when a genuine product taste call, final approval (such as publishing/uploading), or irreversible action requires him.
3. **Artifact-First Handoff:** Once workers finish, ATLAS presents the concrete output (rendered video, preview link, spec, or diff summary) cleanly so Sujay can review and reply directly to ATLAS.
4. **Aligned Voice & Persona:** Grounded in Sujay's updated personality (`C:\AI\agent-stack\memory\who-is-sujay.md` and `vault/08 - ATLAS/Context.md`) — post-Japan (still an introvert, with much less hesitation taking a stand for himself), direct, plain English, visual-first, and candid.
5. **Managed Agents Posture:** `backend/services/agents_bridge.py` handles Anthropic Managed Agents HTTP directly; evaluate during revamp whether cloud Managed Agents (`intel`/`brief`) should remain as background sensors alongside local Claude/Codex/Antigravity/T3 execution runners.
