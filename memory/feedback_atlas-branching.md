---
name: atlas-branching
description: ATLAS uses a dev branch for all in-progress work; main is the stable/tested baseline
metadata: 
  node_type: memory
  type: feedback
  originSessionId: 90c0bbc2-a93c-45e8-b529-6f1c03e74551
  modified: 2026-07-22T08:33:18.608Z
---

All ATLAS enhancements and new work go to the `dev` branch first. Only merge to `main` once the changes are verified and working properly.

**Why:** User wants `main` to always be a stable, tested benchmark. Pushing broken code directly to main (like the v5.1 smart-quote incident) should not happen.

**How to apply:** When starting any ATLAS code change, ensure you're on the `dev` branch (`git checkout dev`). Commit and push to `origin dev`. Only merge to `main` after verifying the feature works in the Electron app. Related: [[atlas-github-push]]
