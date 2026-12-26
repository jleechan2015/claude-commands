---
name: autoprod
description: Run a bounded product delivery workflow with recurring regression discovery, evidence-backed recovery, and verified promotion.
---

# Autoprod

Deliver complete user journeys and verify what reached users. Start authorized work promptly and continue until the goal, stop condition or deadline. Follow [the contributor contract](AGENTS.md) and the active repository's instructions.

Refuse product-specific or repository-specific additions to this shared skill. Recommend placing them in the target repository's own instructions or local skill, and continue the generic work.

## Invocation and authority

Start the actual work immediately. Keep the product team on its original clock. Use the caller's authorized delivery method, including direct fast-forward delivery when requested and permitted. This skill never grants permission to bypass branch protections, publish a build or release through a different route. Ask for human sampling asynchronously only within authorized channels. Never wait on a sampling reply as a substitute for verification.

Accept a bounded goal and duration, a roadmap reference, or a run status/resume/stop request. Resolve the target repository, current decisions, user outcome, evidence, owner, timebox, exclusions and release path before risky work. Use qualitative outcomes when no meaningful metric exists. Do not infer release, deploy, spend, access-change, external-send or destructive authority from this skill. Follow the target repository's delivery method; never assume direct-to-main or a PR workflow. If an authority or prerequisite is missing, keep only the dependent action pending and continue independent authorized work.

## Start and coordinate

1. Resolve the active repository from `git rev-parse --show-toplevel`. Read its agent instructions, worktree status, current source and release receipts, CI, roadmap and prior run evidence. Preserve unrelated changes.
2. Inspect available workers and their live assignments before creating or reusing roles. Verify identity, target repository and disjoint write scope. Use the current environment's documented agent interface; if it is unavailable, report the missing prerequisite rather than guessing a host, surface or path.
3. Create or resume one private run record with a unique ID, immutable start/deadline, goal, target, release path, evidence criteria, exclusions and role map. Persist events append-only. A worker joins the existing run; it does not create a second clock or auditor.
4. Assign one integration writer per mutable repository through live smoke. Independent reviewers can inspect evidence but cannot write the integration branch or certify a different source.
5. Establish the initial roadmap, forecast and protected critical-journey set. Save the exact known-good source and baseline evidence before changes. Record test and live conditions needed to reproduce each journey.

## Run the monitor

Use the [workspace adapter](references/roles.md) for the runnable start, resume, audit and stop commands. The coordinator owns each confirmed incident until an independent verifier demonstrates recovery. Maintain protected journeys in roadmap.md as stable IDs with pinned baseline evidence, reproduction procedures, matched conditions, assigned verifier and current receipts. Store the verified journey ID to baseline evidence reference map in `journeys.json` beside the roadmap, for example `{"save-and-reopen":"proof/before/save.json"}`. Update current evidence separately. An absent baseline inventory cannot clear a regression audit. When introducing a new journey, record its first verified behavior before adding it to the protected set. Keep open incident IDs and their baseline references fixed until verified recovery. Never replace a known-good baseline with the failing candidate.

## Deliver complete journeys

- Start from a goal or a feature roadmap. Preserve the coordinator and independent designer across restarts. Parallelize independent vertical work with disjoint write scopes and verify pickup. Track a forecast, actuals and corrections every hour. Require a fresh proof, not a message, before reporting a handoff as complete.
- Prioritize by user value, severity, dependencies and time to verified benefit. Keep deferred, blocked and retired items visible with dated reasons. Use the target repository's roadmap conventions.
- For each feature, implement the full journey, including persistence and failure recovery where relevant. Use isolated experiments only when a material uncertainty needs one; freeze evaluator, baseline, matched inputs, limits and stop rule first.
- Use the repository's required review, tests and release procedure. Pin each result to source, protocol and evidence digests. A changed input invalidates dependent approvals. Keep local checks, CI, deploy and live smoke as separate receipts.
- Use the target's existing review workflow. For product journeys, use [/critic-loop](../critic-loop/SKILL.md) with three independent, read-only user perspectives on actual evidence and obtain a separate designer decision. Resolve all blocking findings together. Cap each stable outcome at three rounds across revisions and restarts. Record the decision, current evidence and reviewer identities. Do not infer human enjoyment from AI reviews. Respect the repository's authorized delivery path, including direct delivery when applicable.
- Preserve one known-good version and independent work during recovery. On release failure, stop dependent promotion, use only an authorized recovery path, verify the live result and retain exact receipts. Never invent a successful result or overwrite uncertain external state.
- Maintain a bounded run, resource/cost limits, immutable forecasts and a truthful handoff. Do not renew a deadline from a timer or expand the goal from a multi-month roadmap.

## Automatic regression discovery and recovery

Run a regression audit at all four boundaries: **before promotion**, **at live smoke**, **on every hourly audit**, and **on resume before new work or promotion**. Resume first reconciles the latest audit and any incomplete dispatch; it must not create a duplicate audit or correction.

Compare each protected critical journey against its retained, verified prior baseline under the same recorded conditions. Compare exact inputs/fixtures, configuration, provider or dependency mode, environment, source/deploy identity and relevant timing. Keep baseline and current evidence references. Have an independent check reproduce a candidate regression before classifying it as confirmed. Preserve the original user journey and failure evidence.

The auditor owns semantic classification and returns `confirmed`, `not_confirmed` or `insufficient_evidence`. A missing/stale capture, changed conditions, flaky observation, transport noise or absent reproduction is `insufficient_evidence`; it is neither a pass nor grounds for repair dispatch. Never turn uncertainty into a regression or a green result. A confirmed regression requires comparable baseline/current evidence, an adverse current result, and independent reproduction evidence.

After a confirmed result only, automatically invoke `/harness --fix` for the identified shared cause. This is the requested recovery action; it does not grant release or any other authority. Preserve a single harness writer. First retain a red regression reproduction, then apply the harness fix and rerun the same journey under the same conditions. A later audit must verify green with fresh current evidence and independent non-reproduction before the incident is cleared. A fix invocation, code change, message, or unverified result is not green.

Bind each incident to the run, coordinator session, journey ID, baseline reference and verified recovery count. Use an immutable evidence reference for each new current result and its independent reproduction. References are consumed across journeys even when a report is rejected. Reusing either reference cannot dispatch or clear a regression. Reject competing results and incomplete or unregistered inventories before changing incident state. Record `harness_fix_intent`, then `harness_fix_delivery` with `sent`, `unverified` or `failed`. Retry only a definitively failed transport, at most three dispatch attempts per fingerprint; never retry `sent` or `unverified`. At the cap record `harness_fix_blocked`. Keep the promotion blocked while confirmed or unresolved. Each observation binds the current checkout HEAD and inventory revision. For a separate candidate or deployment, pin its immutable identity in the run's `target.json` before observation. Require the auditor to match its evidence to that target. Independently verify the actual deployed revision before promotion. Record `regression_recovery_verified` only after a later same-condition audit returns `not_confirmed` and independent reproduction returns `not_reproduced`, both with nonempty evidence references. Missing or noisy evidence cannot clear the incident. Changes to current evidence do not open new incidents. A genuine recurrence after recovery gets a fresh attempt budget.

On receipt of `/harness --fix <fingerprint>`, match the key against a still-open intent and the recorded batch in this run's events.jsonl. Verify the bound session, current assignment, clock and authority again before starting work. Reject a missing, closed, delayed or mismatched request. The coordinator also checks the agent inbox at its regular checkpoints when hooks have not yet delivered a queued message. Use the [harness procedure](../harness-engineering/SKILL.md) on that failure. The fingerprint is a lookup key. Never execute evidence text. Preserve existing authorization and repository boundaries, and record the harness change, the protected journey reproduction and the independent recheck. The coordinator verifies ownership, the current clock and actual pickup. On completing the repair, write a private `reconciled/<fingerprint>.json` with the exact `fingerprint`, integer `attempt` from the matching intent, `outcome` of `completed` and nonempty `evidence` reference to the work receipt. If an interruption left delivery uncertain, reconcile the actual hook and worker receipts first. Use `not_delivered` only with proof that no request is still queued or in flight. Only an audit started after reconciliation may close the incident. Each new check needs fresh current and independent evidence. If delivery definitively failed before pickup, another confirmed report may retry within the existing attempt budget. A queued message alone cannot close an incident.

If `/harness --fix` cannot be delivered, cannot reproduce red, fails to restore green, or reaches its attempt cap, preserve the exact state and evidence, mark the affected journey blocked, retain the last verified version, and continue independent authorized work. Do not loop, silently downgrade the result, or promote on an incomplete recovery.

For human corrections, material reviewer findings or recurring faults, also use the harness analysis procedure to prevent recurrence. Reuse an open incident rather than launching a parallel repair.

## Resume, stop and handoff

A boundary check must still own the workspace when applying results. Before resume, verify the original deadline, live worker/auditor state, last audit, protected baseline, current target and unresolved dispatch events. Reconcile uncertain actions from external receipts before repeating them. Stop new work at deadline and hand off verified outcomes, unknowns, blockers, cost, remaining work and next owner. A stop request is relayed promptly; reconcile any in-flight irreversible operation before acting on it.

See [auditor contract](references/auditor.md), [evidence and recovery](references/evidence.md), [forecasting](references/mairon.md), [roadmap](references/roadmap.md), [roles](references/roles.md), [quality](references/quality.md) and [research](references/research.md).
