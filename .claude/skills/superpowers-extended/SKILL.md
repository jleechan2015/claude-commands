---
name: superpowers-extended
description: "Use /superpowers-extended or /se to brainstorm interactively, write a behavior spec, technical design and implementation plan, and obtain independent transcript-to-plan sign-off."
disable-model-invocation: true
---

# Superpowers Extended

Use this workflow when explicitly requested. Preserve the full interactive
[Superpowers brainstorming process](../superpowers-brainstorming/SKILL.md).
Read that skill now. Load each linked owner before applying its steps. Follow its discovery, dialogue, alternatives, design
presentation and revision steps before planning implementation. The user owns
product decisions. Reviewers check fidelity and feasibility.

## 1. Establish the decisions in conversation

- Read the relevant existing work, open decisions, user requests and corrections.
  Keep a running decision log with stable message references. A later correction
  supersedes the earlier answer. Keep the historical answer in the transcript.
- Resolve routine details from the project. Ask one material question at a time
  in ordinary chat. Explain the trade-off, lead with a recommendation, offer
  meaningful alternatives and leave room for another answer. Wait for the user
  before settling that question. Continue independent research meanwhile.
- When a reference product matters, distinguish verified behavior with sources,
  inference, unknowns and the user's decision. Label engineering defaults and
  examples. Neither establishes an operator requirement.
- Present a coherent experience in manageable sections. Honor requested review
  points. Revise it with the user. Resume from settled decisions on later turns.
  Never auto-approve unresolved choices. Identify any conflicting evidence.

## 2. Write the behavior spec first

Use [user-story](../user-story/SKILL.md) for every affected journey, including
headless consumers and operators. Use the user's requested locations or the
project's document owner. Keep the following three artifacts separately
addressable and cross-linked. Extend existing authoritative documents where
appropriate. Preserve a stand-alone, implementation-free product spec.

Give each requirement and story an ID. Record actors, goal, initial state,
entry point, ordered actions and responses, branching choices, failures,
recovery, persistence, return visits and observable acceptance criteria. Include
scope exclusions and unresolved decisions. A reader should be able to describe
the complete experience without reading source code. Distinguish a proposal
from existing behavior. Identify old requirements that are superseded.

### Produce the applicable expected evidence

Apply every relevant row to each journey. A UI backed by a model and service
needs all three. Explain why a genuinely absent surface is inapplicable.
Label all design examples **expected** and use coherent synthetic data.
Keep actual implementation evidence separate.

| Surface | Required artifact |
| --- | --- |
| UI, game or animation | An actual visual storyboard with linked, viewable mocks for each materially distinct state and transition. Cover primary and alternate paths, entry, empty, loading, success, partial, error, retry, cancellation and return where applicable. Include target viewport sizes, phone and desktop variants where supported, layout proportions, content, controls, focus, accessibility and motion. Annotate what changes and map each frame to a story and acceptance check. Open and inspect the visuals. A prompt or a prose description alone leaves the mock missing. |
| Backend or headless | In the technical design include complete raw expected requests and responses for success and meaningful failure cases. For HTTP include method, path, query, relevant headers, body, status and response headers/body. Explicitly represent an empty body. For a CLI, job, event or internal boundary show equivalent arguments, input, output, errors and exit status or acknowledgement. Show actual expected stored records before and after, including unchanged state on refusal, ordering, retries and side effects where relevant. |
| Model or agent | At every distinct model boundary provide the complete serialized expected provider request and response. Include model and settings, messages in order, system instructions, retrieved context, image or attachment fixtures, tool definitions, schema, raw outputs, finish status and usage when returned. Include complete tool call/result exchanges and follow-up requests, streamed chunks and termination when relevant. Show rejection, malformed output, outage and recovery cases that affect the story. Separate provider output from application interpretation and resulting state. |

Use full, inspectable files for large examples with links and checksums.
Never use ellipses for omitted payloads or include real secrets, hidden
reasoning or private instructions from the authoring session. Use synthetic
application prompts. For nondeterministic outputs, give one complete valid
example plus checkable invariants and a counterexample. Keep sample wording
out of required application behavior unless the user prescribed it.

## 3. Write the technical design

Translate each story into component responsibilities, boundaries, state
ownership, lifecycle, failure handling, access, concurrency and recovery.
Include relevant migration, compatibility, observability, cost and rollout
decisions. Identify which defaults remain proposals. Link the raw fixtures
above. Validate syntax, matching IDs, state transitions and that an invalid or
replayed operation produces the specified result. Trace a complete success
and a materially different failure from initial input through final outcome.

## 4. Define completion and plan the work

Read [ironclad](../ironclad/SKILL.md) and
[evidence standards](../evidence-standards/SKILL.md) (also called /es).
Apply their design and review requirements to the saved documents. For each
exit criterion record a binary outcome, an executable command or repeatable
observable check, inputs, expected result, a negative control, an independent
verifier and the authoritative evidence location. State what would falsify
the claim. Specify how to pin the tested revision and environment, preserve
raw failure and success evidence, and repeat the check after a fix.
For design-stage [critic review](../critic-loop/SKILL.md), inspect the
specification, criteria, evidence plan and mocks against the same revision.
Keep the independent Ironclad assessment distinct. A planning review can
approve the criteria. Leave unexecuted checks unverified.

Use [Superpowers writing plans](../superpowers-writing-plans/SKILL.md) to
write the implementation plan. Include real file paths, dependencies, test
fixtures, exact commands, expected failures, minimal implementation steps,
green checks, regressions and commit boundaries. Mark non-behavior tasks
with the reason TDD does not apply and a concrete verification step.
Identify parallel work with disjoint ownership, integration order and release
checks. A planning-only request ends with the reviewed documents.

Maintain a traceability table across the packet. Use one row per acceptance
criterion and check both directions for omissions and invented scope.

| Transcript decision | Requirement / story / acceptance | Mock or raw case | Design section | Plan task / test | Exit criterion / proof |
| --- | --- | --- | --- | --- | --- |

## 5. Obtain independent sign-off on the exact packet

1. Preserve the full user-facing conversation, including questions, choices,
   answers and corrections. Follow applicable transcript publication policy.
   When authorized, append the verified unlisted Gist URL at the bottom of
   each design and spec. Pin the transcript revision and hash for review.
   If external disclosure is unavailable use the authorized local packet
   and report any missing publication. Never send material without authority.
2. Freeze the transcript, decision log, spec, stories, technical design, plan,
   trace table, exit criteria, mocks and raw fixtures. Record relative paths,
   per-file SHA-256 values and the bundle digest in a separate manifest.
   Keep the review receipt outside the hashed packet. Include expected and
   failure cases for each journey. Resolve linked assets to actual bytes.
   Do not substitute an updated transcript for the pinned review copy.
3. Use [advice](../advice/SKILL.md) in saved-document mode or authorized
   independent cloud reviewers. Honor named reviewers, applicable quorum and
   mandatory review routes. With a cloud route use independent reviewers who
   did not author the packet. If no other quorum applies, require two
   full-scope approvals. Record reviewer identity, packet digest, coverage,
   verdict, findings and disposition for each. Give every reviewer the same complete packet.
   Require access to all files and direct inspection of each mock. Preserve
   source identities and exact verdicts. A response acknowledging receipt,
   a summary or several partial readings cannot establish full coverage.
4. Put the review questions in the packet so cold reviewers can follow their
   required transport templates. Ask whether the spec matches the latest
   transcript decisions, the design implements the spec, the plan covers the
   design and every story, and the exit checks would catch an incorrect
   implementation. Require a verdict on each link, missing or extra behavior
   with source references, and any evidence gaps.
5. Reconcile findings against the user’s words. Correct genuine gaps at their
   source and propagate corrections through dependent artifacts. Rehash
   changes and obtain renewed sign-off on the updated scope. Follow the
   reviewer workflow for unchanged coverage. Resolve material product choices
   with the user. Report missing or dissenting reviews accurately.

Return links to all three artifacts, the traceability table and evidence,
the exact reviewed bundle, reviewers and verdicts, changes made, outstanding
choices and unverified checks. Claim design sign-off only for fully covered,
approved material. It grants no code, deployment or spending authority.
Continue already authorized independent work in parallel and follow existing
authorization for implementation after sign-off.
