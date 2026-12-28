---
name: pr-workflow
description: Alias for the canonical pr-lifecycle PR workflow skill (/pr-workflow, /prw).
metadata:
  type: policy
---

# /pr-workflow — PR workflow alias

The workflow manager defaults to verified Stage 5 `FINAL_READY`. Forward an explicit nudge for scoped dispatch without asking again. Preserve narrower user instructions.

AI PR reviews under `/pr-workflow` follow the reviewer preference in [review-routing](../pr-lifecycle/review-routing.md#codex-review-dispatch): prefer all healthy cloud agents over local CLIs first (Dots, Gemini Agents G1–G3, Instinct, and Muse and Claude Duet when healthy and within budget), and fall back to local CLIs only when those cloud seats are unavailable or unhealthy, or when the review specifically requires local execution. Record each completed AI review as proof by linking its full sanitized review text in an unlisted Gist URL directly in the PR description; a short summary alone is not sufficient proof.

Read and follow [PR Workflow Manager](../pr-workflow-manager/SKILL.md) first; it inspects repository rules and directs readers to [pr-lifecycle](../pr-lifecycle/SKILL.md) as the sole shared lifecycle contract. This alias adds no independent rules and takes the user's arguments as data.

[draft-first-pr](../draft-first-pr/SKILL.md) is a legacy alias. If the manager or lifecycle is unavailable, report the missing dependency rather than reconstructing stale rules.
