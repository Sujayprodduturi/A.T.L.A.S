# ATLAS True Personal Assistant Revamp

ID: atlas-true-assistant
Home: C:\A.T.L.A.S
Created: 2026-12-04
Main session: unclassified-draft
Source: User direction 2026-12-04 (revamp ATLAS into autonomous cross-harness personal assistant)
Depends on: none
Spec: pending
PRs: none

## Request
Sujay wants ATLAS revamped into a true AI assistant / chief-of-staff:
- Works alongside him while he handles parallel workflows (Content production, startup ideation, pen-to-paper writing).
- Can be messaged with a high-level outcome (e.g., "publish a short/reel/clip or animation reel") and independently launch/supervise Claude Code, Codex, Antigravity, or T3 Code sessions in the target workspace (`C:\Content`, `C:\Copilot`, etc.).
- Resolves intermediate technical/creative questions itself using repo + global memory, surfacing questions to Sujay only when actually needed (e.g., taste verdict, publish gate, irreversible step).
- Hands back finished deliverables (rendered video, deliverable artifact) directly for review and dialogue.
- Embodies Sujay's personality and updated context (`C:\AI\agent-stack\memory\who-is-sujay.md` + `vault/08 - ATLAS/Context.md` post-Japan profile).
- Evaluates Anthropic Managed Agents (`backend/services/agents_bridge.py`) vs local CLI/T3 runners as the orchestration backbone.

## Current position
Captured as draft plan after unifying global skills, memory, and `C:\A.T.L.A.S\CLAUDE.md` / `memory/`. Ready for `/grill-with-docs` + `/architect` when Sujay kicks off the ATLAS revamp.

## Journal
- 2026-12-04 [user decision]: Defined ATLAS vNext goal (autonomous cross-harness orchestration for Content & ideation, minimal interruption, artifact handback, updated personality). Confirmed `agents_bridge.py` calls Managed Agents directly without `managed-agents-mcp`.

## Delivery
TBD during `/grill-with-docs` and `/plan-write`.

## Resolution
Pending.
