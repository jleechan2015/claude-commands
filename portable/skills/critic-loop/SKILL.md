---
name: critic-loop
description: Run three independent, adversarial reviews of a saved design or supplied implementation evidence.
---
# Critic loop for a saved design

Give three independent read-only critics distinct user lenses and the same exact saved design, mocks/examples and acceptance criteria. They inspect those artifacts and return APPROVE or REVISE with a score out of 10, two concrete strengths and all blockers ordered by severity, with nits separate; plans and mocks are not evidence of working product behavior.

When called by `/sq` or `/ironclad` for these reviews, use three independent read-only critics with distinct user perspectives. At design time, inspect the saved spec, exit criteria, proof plan and pinned artifacts. At completion, run a separate panel against the actual evidence and implementation revision for each saved criterion. Design verdicts do not carry over. Require three approvals on the current inputs. If a critic is missing or proof is insufficient, report the affected phase incomplete.

Return the verdicts and findings to the caller. These reviews stop here, without running product checks, editing, committing, pushing or invoking `/pr`.

The owner resolves blockers and resubmits changed inputs within the caller’s limit or three rounds. Record each verdict against the phase, saved design hash and reviewed evidence. No tracker, cmux or additional Advice steps.

Always check for and follow any **in-repo version** of `critic-loop` and its repo-specific instructions before falling back to this global skill.

For interactive products, UIs, or games, critics MUST play like **real human players** (real interactive player controls/UI where applicable, organic exploration, realistic pacing/misclicks/recovery, and independent isolated personas)—never substituting scripted loopback API/HTTP calls or one sequential single-agent pass and calling it "real player" testing. If headless/scripted-only testing is all an environment allows, the critic verdict MUST explicitly label it as a **scripted/headless contract check, NOT real-human play** and list the unverified human/UI gaps.
