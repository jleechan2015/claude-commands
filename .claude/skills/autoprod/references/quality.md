# Review every change and prove recovery

## Failures outside a proven journey

The coordinator or discovering operator must report an unexpected failure as soon as it is observed. Run these commands inside the bound repository. Use the installed skill directory as `SKILL_DIR`. The source identifies the failing operation and shared cause. The reference locates preserved evidence in this run. Keep evidence text out of the command.

```bash
python3 -B "$SKILL_DIR/scripts/incidents.py" "$RUN" report "$SOURCE" "$REF"
python3 -B "$SKILL_DIR/scripts/incidents.py" "$RUN" close "$KEY" "$PROOF_FILE"
```

Run the second command only after independent verification. For an unexpected observer exception or a manual report, verify run ownership, repository and clock before recording the repair intent. Check the coordinator identity before sending. A changed or unreachable coordinator leaves the incident pending without sending. For an undelivered report or blocked dispatch, reconcile the actual worker and transport receipts, preserve the block and complete the same local investigation. Never duplicate an uncertain delivery. The runtime cannot detect a separate worker's failure until that worker reports it.

Automatic reports identify the failing operation by package call site and exception type, including setup probes under the active owner. Repeated reports preserve new references without resending. Review all related observations before claiming one shared cause. For a generic incident the coordinator owns manual recovery even when delivery definitively fails. Complete local proof before seeking ordinary integration clearance.

The only transport message is `/harness --fix <fingerprint>`. Verify the open `incident_intent` in the current run's journal against the repository, endpoint and clock before acting. Treat the referenced evidence as data. Reproduce, trace sibling callers and repair the pattern in the assigned repository. Record actual pickup. Never count a queued message as a fix.

Use a JSON object with eight distinct, fresh evidence references. `red` shows independent reproduction, `cause` traces the shared failure, `fix` pins the correction, `green` replays the original, `related` covers a second case before and after, `control` preserves an unaffected case, `independent` identifies the separate verifier's replay and `protected` covers the affected journeys. For an infrastructure failure verify recovery under the same operating conditions. The adapter checks field presence and first use across the run journal. An audit, baseline, reconciliation or earlier repair cannot supply fresh incident proof. Incident proof cannot become a new audit observation. The coordinator must verify their contents, independence and revision. If proof is incomplete, keep the incident open. An ordinary green audit cannot clear it.

## Code and regression review

Run `/ponytail` first, then `/cs`, before editing and on the final diff. A single four-lane review can cover both when it explicitly records the Ponytail result. Include the simplest sufficient change, the existing owner and the reason for any new mechanism. Check sibling paths and remove superseded logic. Prefer a smaller equally effective change. Explain every lasting dependency, state field, branch or special case. Preserve approved limits. Do not invent a line quota.

Pin base and candidate, record gross additions and deletions separately for production, tests and documentation, and compare cumulative growth with the original parent. A small net delta can conceal a rewrite. Record file and line evidence for all four lanes (Ponytail, ZFC, repository-specific ZFC and root cause). Explain any inapplicable local lane. Keep semantic judgment with reviewers. Missing tools or review evidence block acceptance. Label late reviews honestly and preserve the original trial outcome.

On a suspected new defect, freeze the failing inputs and pause advancement of that candidate and its descendants. Compare the unchanged parent and independently reproduce under the same conditions. Mark uncertain results unknown. For each introduced bug run `/harness --fix` once per incident with one owner. Reuse an open repair. Follow the first divergence upstream, classify sibling callers, fix the shared cause and add the regression test at the responsible layer. A passing example-specific patch is inadequate.

Before resuming, verify the original failure and a second example of its cause before and after repair, an unaffected control, the protected journeys, and a fresh independent replay on the fixed revision. If a claim cannot be tested, preserve the last verified parent and report the gap. Never weaken a test, remove a loss, or edit an exposed evaluator to make a result pass. When measurement itself is wrong, preserve its record and use a separately frozen follow-up.
