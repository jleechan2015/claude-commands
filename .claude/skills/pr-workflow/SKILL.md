---
name: pr-workflow
description: Alias for the canonical pr-lifecycle PR workflow skill (/pr-workflow, /prw).
metadata:
  type: policy
---

# /pr-workflow — PR workflow alias

The workflow manager defaults to verified Stage 5 `FINAL_READY`. Forward an explicit nudge for scoped dispatch without asking again. Preserve narrower user instructions.

AI PR reviews under `/pr-workflow` follow the standing rules in [review-routing](../pr-lifecycle/review-routing.md#codex-review-dispatch), [review-records](../pr-lifecycle/review-records.md#publication-and-receipt-integrity), and [harness-engineering](../harness-engineering/SKILL.md): prefer all healthy cloud agents over local CLIs first; record each completed AI review as proof by an unlisted Gist URL of its full sanitized text in the PR description; and run `/ponytail` and `/cs`, cloud agents first, for harness changes over 150 LOC in a PR or a direct commit.

Read and follow [PR Workflow Manager](../pr-workflow-manager/SKILL.md) first; it inspects repository rules and directs readers to [pr-lifecycle](../pr-lifecycle/SKILL.md) as the sole shared lifecycle contract. This alias adds no independent rules and takes the user's arguments as data.

[draft-first-pr](../draft-first-pr/SKILL.md) is a legacy alias. If the manager or lifecycle is unavailable, report the missing dependency rather than reconstructing stale rules.
