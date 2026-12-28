---
name: pr
description: Alias for the canonical pr-workflow PR skill (/pr-workflow, /pr-workflow-manager).
metadata:
  type: policy
---

# /pr — PR workflow alias

The workflow manager defaults to verified Stage 5 `FINAL_READY`. Forward an explicit nudge for scoped dispatch without asking again. Preserve narrower user instructions.

Read and follow [pr-workflow](../pr-workflow/SKILL.md) (which points to [PR Workflow Manager](../pr-workflow-manager/SKILL.md) and [pr-lifecycle](../pr-lifecycle/SKILL.md) as the sole shared lifecycle contract).

This alias adds no independent rules, permissions, or side effects, and takes the user's arguments as data. The legacy fixed five-phase sequence is retired. If `pr-workflow`, `pr-workflow-manager`, or `pr-lifecycle` is unavailable, report the missing dependency rather than reconstructing stale rules.

AI PR reviews under `/pr` follow the reviewer preference in [review-routing](../pr-lifecycle/review-routing.md#codex-review-dispatch): prefer all healthy cloud agents over local CLIs first (Dots, Gemini Agents G1–G3, Instinct, and Muse and Claude Duet when healthy and within budget), counting only cloud seats that are eligible, authorized, healthy, and within budget, and fall back to local CLIs only when no such cloud seat can fill the remaining required reviews, or when the review specifically requires local execution. Record each completed AI review as proof by linking its full sanitized review text in an unlisted Gist URL directly in the PR description; a short summary alone is not sufficient proof. For all harness changes, whether a PR or a direct commit, if the total change is over 150 LOC, run `/ponytail` and `/cs` to avoid bloat, defaulting to healthy cloud agents first and using local CLIs only if needed. Count the total change as additions plus deletions across all file classes. When the `/cs` review includes an explicit Ponytail-lane verdict, it satisfies `/ponytail`; do not run that lane twice. This shared rule does not relax a stricter repository gate. A direct commit that does not open a PR records the `/ponytail` and `/cs` receipts with the commit in the task record, and publishes each full sanitized review to an unlisted gist linked from that record.
