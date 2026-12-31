---
name: pr
description: Alias for the canonical pr-workflow PR skill (/pr-workflow, /pr-workflow-manager).
metadata:
  type: policy
---

# /pr — PR workflow alias

The workflow manager defaults to verified Stage 5 `FINAL_READY`. Forward an explicit nudge for scoped dispatch without asking again. Preserve narrower user instructions.

Read and follow [pr-workflow](../pr-workflow/SKILL.md) (which points to [PR Workflow Manager](../pr-workflow-manager/SKILL.md), [pr-lifecycle](../pr-lifecycle/SKILL.md), and [pr-driver-protocol](../pr-driver-protocol/SKILL.md) as the sole shared lifecycle contract).

This alias adds no independent rules, permissions, or side effects, and takes the user's arguments as data. The legacy fixed five-phase sequence is retired. If `pr-workflow`, `pr-workflow-manager`, or `pr-lifecycle` is unavailable, report the missing dependency rather than reconstructing stale rules.

AI PR reviews under `/pr` follow the standing rules in [review-routing](../pr-lifecycle/review-routing.md#codex-review-dispatch), [review-records](../pr-lifecycle/review-records.md#publication-and-receipt-integrity), and [harness-engineering](../harness-engineering/SKILL.md): prefer all healthy cloud agents over local CLIs first; record each completed AI review as proof by an unlisted Gist URL of its full sanitized text in the PR description; and run `/ponytail` and `/cs`, cloud agents first, for harness changes over 150 LOC in a PR or a direct commit.
