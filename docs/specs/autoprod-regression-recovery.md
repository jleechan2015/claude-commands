# Automatic regression recovery for bounded product runs

## Outcome

A coordinator can protect previously verified journeys during a timed run. The monitor checks them at planning, before and after integration, during live smoke, hourly and on resume. A confirmed regression starts a bounded harness repair on the verified coordinator surface. The shared skill refuses repository-specific additions and directs them back to the consuming repository.

## Non-goals

No service deployment, new account, paid trial, replacement scheduler, product scenario or new release permission. No evaluation of a user-facing screen. A transport receipt alone never establishes execution or recovery.

## User stories

As an operator I want a regression discovered without a manual prompt, a single accountable repair owner and a trustworthy explanation if proof is incomplete. As a project maintainer I want the project to supply its own baselines and release rules without changes to the generic library.

## Acceptance

A verified comparison and independent reproduction can trigger a single command for an incident. Stale, missing, incomparable, unregistered and conflicting results cannot clear a journey. An ambiguous send or an orphan intent survives a restart and cannot dispatch again. A confirmed pre-send failure may retry only within three attempts. Fresh evidence can close an incident and a later recurrence has its own identity. A stop or expired clock prevents new work.

## Early detection and integration

The user requested checks before and after integration without requiring a PR everywhere. The [integration procedure](../../.claude/skills/autoprod/references/integration.md) covers both routes. The read-only auditor challenges the intended scope before coding, then compares the full candidate to the frozen plan. A live human grant is required for a protected change when the target policy says so, at any size. Where a PR is required, final readiness is independently necessary. A direct commit requires its authorized route and exact head. Use a fresh read of the landed commit before downstream promotion. Any disagreement blocks that transition. The CLI has no write access to the remote through these checks and cannot stop unrelated clients.

## Expected evidence

The following is a synthetic example for the local dispatcher, with no external side effects. Before the first transition the run contains a registered baseline and no events.

```json
{"journey-a":"baseline-1"}
```

For this example the auditor returns one line on an hourly audit. See the [auditor contract](../../.claude/skills/autoprod/references/auditor.md) for additional integration fields at explicit boundaries.

```json
{"summary":"measured","next":"repeat the same check","steer":"","stop":false,"regressions":[{"verdict":"confirmed","journey_id":"journey-a","baseline_evidence_ref":"baseline-1","current_evidence_ref":"current-1","reproduction":{"result":"reproduced","evidence_ref":"repro-1"},"cause":"Journey fails after the current change","recommendation":"invoke_harness_fix"}]}
```

The adapter appends one validated batch and a durable intent to events.jsonl. On restart it handles any confirmed journeys that never reached the intent stage, leaving uncertain deliveries pending. It sends the agent inbox only the literal command and digest of the run, coordinator session, journey, baseline and recovery generation. The coordinator looks up the incident in its current run. When the hook accepts the message the audit returns `pending repair: sent` and records delivery. A repeated audit in that generation has no new send. The coordinator records a completed or definitively undelivered request with evidence and the matching integer `attempt` from the recorded intent in its fingerprint-specific reconciliation file before a later verifier can close the incident. Only a completed attempt can proceed to recovery. The verifier then independently checks the original failure, a related case, an unchanged control, the protected suite and both design reviews. Replace the example fingerprint and revision with the recorded values.

```json
{"summary":"measured","next":"continue","steer":"","stop":false,"quality":{"revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","verdict":"pass","proposal_ponytail":"plan#reuse","proposal_cs":"plan#cs","final_ponytail":"diff#reuse","final_cs":"diff#cs","prod_added":2,"prod_deleted":1},"regressions":[{"pattern":{"fingerprint":"<incident digest>","verdict":"pass","related_red_ref":"sibling-red","related_green_ref":"sibling-green","control_ref":"control","protected_ref":"suite"},"verdict":"not_confirmed","journey_id":"journey-a","baseline_evidence_ref":"baseline-1","current_evidence_ref":"new-pass","reproduction":{"result":"not_reproduced","evidence_ref":"new-verification"},"cause":null,"recommendation":null}]}
```

The next event is `regression_recovery_verified` for the same fingerprint. The result is `clear` only with complete coverage and no open incidents. No product state is written by this adapter.

## Proof plan and mock exemption

Exercise the actual dispatcher with isolated files and a transport double, including a failed deadline, stale evidence and role replacement. Inspect the installed command and rerun the tests from a fresh installation. Use a private run and synthetic journey to verify actual transport when available. No visual mock is applicable because the change is a CLI workflow and documentation.

## Risks

An agent may misclassify an observation. Keep semantic judgment with the auditor and independent verifier. Bind the mechanical checks to the configured inventory, scoped run, current role, clock and durable evidence. Reconcile uncertainty against the coordinator's actual receipts before retrying. Maintain the earlier verified release while recovery is pending.
