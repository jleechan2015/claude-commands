# Catch mistakes at the earliest decision

The user requested prevention before integration and detection afterward, with no PR by default. The target repository and live instructions determine which actions are allowed. Retain one writer and the existing read-only auditor. Run the following checks with the same clock and run directory. The CLI returns evidence status only. It cannot authorize an action, intercept another shell or enforce remote branch protection.

## Before coding

Read the live request, current base instructions, rules nested under intended paths, branch restrictions and any existing PR body or holds. Resolve conflicts before assigning affected work. Have the auditor independently identify the strongest reason this change might need stricter treatment. Use the intended behavior and its effects as well as the paths. A tiny change may require explicit approval. A candidate cannot relax the rules governing itself.

Record the source citations, intended effects, route, repository, target ref and required approvals in immutable policy and scope records. Pin their references in private `target.json`. Select `direct` only if authorized, or `pr` when a PR is required. If neither is established keep work local. Call `runtime.py plan "$RUN"`. A successful plan checks the intended route only. Approval to integrate can be obtained later.

```json
{"base":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","route":"direct","requires_human":true,"policy_ref":"policy/1","scope_ref":"scope/1"}
```

## On the first diff and before integration

Compare every changed file and its effects to the plan. Replan on a new base, route, policy or scope, including a newly discovered protected class. Use the stricter applicable requirement until uncertainty is resolved. Count production additions and deletions over the entire diff only after classification. Inspect the underlying checks individually and their timestamps. A total can include skipped or neutral jobs. Reuse the repository's required verification, including independent evidence and review. Identify who may perform the action.

Add `candidate` (full Git ID) and `authority` with `kind` of `human` or `standing`, exact candidate `revision` and `ref` to verified permission. When explicit approval applies, the authorized human and scope must be verified at the original source. Agent steering, a PR comment claiming permission, a green suite, queue membership and reviewers' votes cannot supply it. Do not store private messages in the repository.

For a PR, verify the actual PR, full body, final independent receipt, current checks and mergeability. Require the final ready state specified by its workflow. Record `readiness` with `stage` of `FINAL_READY`, candidate `revision` and `ref` to the verified closing receipt. For the staged PR lifecycle this is Stage 5. An undraft or a label alone is insufficient. Direct integration needs no PR or PR stamp.

Run `runtime.py preflight "$RUN"`. On any open question withhold the affected action. Immediately re-read authority, holds, base and head before the write. Use the repository's exact-head merge or authorized fast-forward path. If a fact changed, invalidate the decision and repeat the affected checks. Never turn a failed PR gate into a direct push.

## After integration

Before promoting further, add the actual `landed` Git ID to the unchanged target and run `runtime.py landed "$RUN"`. Have an independent auditor reconstruct the whole decision from the prior base and landed diff. Match target ref, accepted head, parent and resulting tree, including any squash or merge transformation. Verify the resulting behavior and affected negative controls. Direct delivery must land the reviewed commit. Report any unauthorized write, missing check or unexpected change immediately. Preserve receipts, pause descendants and run the incident procedure on confirmed defects. Reverting, deploying or rewriting history requires its own authority. On resume or hourly audit reconcile unexpected landings even when no preflight ran. A later review cannot retroactively approve a write.

After a separately authorized deployment verify the deployed revision and run `runtime.py smoke "$RUN"`. Preserve both the reviewed source and the exact delivered result. A changed or incomplete record requires fresh verification. When tools are unavailable use the same checks with the coordinator and record the missing automation.
