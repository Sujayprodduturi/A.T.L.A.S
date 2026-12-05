---
name: feedback_atlas-github-push
description: Always push ATLAS changes to GitHub after every modification — commits are the changelog
metadata: 
  node_type: memory
  type: feedback
  originSessionId: 90c0bbc2-a93c-45e8-b529-6f1c03e74551
---

Always commit and push to the ATLAS repo (https://github.com/Sujayprodduturi/A.T.L.A.S) after every change. GitHub commits are the way to track progress/changes in the ATLAS codebase. Can read the repo's commits at any time to understand current state.

**Why:** User wants GitHub to be the single source of truth for ATLAS development history. Commit messages should be descriptive enough to reconstruct what was done.

**How to apply:** After completing any code change to `C:\A.T.L.A.S`, stage relevant files, write a detailed commit message, and `git push`. Do this every time, not in batches.
