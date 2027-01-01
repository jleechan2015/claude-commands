---
name: user-story
description: Define or audit portable, behavior-first user journeys and experience contracts, with visual examples when the product has a UI. Slash command /user-story.
---

# /user-story — behavior-first experience contracts

Produce or audit a product experience spec that lets a teammate understand what a person is trying to do, what they encounter, and how the product responds. Cover user-visible behavior and relevant non-UI outcomes without turning the story into an implementation plan. Works for apps, sites, games, tools, and services.

## Scope and handoff

- Start from the user's request and the active repository's instructions. Look for a repo-local companion such as `.claude/skills/user-story-*/SKILL.md`; use it for product-specific paths, terms, constraints, and evidence.
- Keep this skill portable. Never copy product IDs, private paths, or one product's assumptions into the generic contract.
- `/user-story` can run on its own. `/se` may use it when a request needs a durable user-journey or experience-contract artifact; do not require `/se` or duplicate its overall orchestration here.
- Keep the artifact proportionate to the request. For an audit, report gaps and their impact; do not silently turn it into a rewrite.

## Story contract

Write each story as `As a <person or role>, I want <goal>, so that <benefit>` or an equally explicit statement of actor, outcome and value. Give each story a stable ID, priority when useful, and source or rationale. Split work until each story describes one coherent outcome.

Acceptance criteria describe observable outcomes, each with a stable reference. Use Given/When/Then when prior state or sequence changes the result; otherwise use a concise checklist. State what a person can see, hear, do, receive, or observe in the resulting record. Avoid internal names and implementation recipes.

For each journey, describe enough of the path to make it actionable:

1. **Entry and trigger:** who starts, what they want, and how they arrive here.
2. **Starting conditions:** relevant account, permissions, saved state, or prerequisites.
3. **Main path:** user actions, system responses, choices, and meaningful transitions in order.
4. **Alternatives:** materially different choices, returning-user paths, and branches that change the outcome.
5. **Persistence and access:** what is saved, for how long or where it is available, who can see or change it, and what happens on refresh, return, or another device when relevant.
6. **Failures and recovery:** invalid input, unavailable dependencies, empty results, interruption, timeout, denied access, and retry or escape paths that matter to this journey.
7. **Completion:** the user-visible result and how the person knows the goal was met.

Do not invent unsupported behavior. Mark unresolved decisions and assumptions plainly, name their user impact, and identify who or what can resolve them. Include only branches relevant to the request and product risk; this is not a demand to enumerate every theoretical combination.

## Keep experience and technical design connected

The user-story layer owns intent, journey, outcomes, and acceptance. It may describe non-UI behavior when it changes what a user can accomplish or trust, including notifications, background completion, generated content, data retention, integrations, and shared access.

When an outcome depends on a technical contract, link to the relevant design/API/data/operations document instead of embedding implementation detail in acceptance criteria. Keep the relationship explicit: identify which user outcome the linked contract supports, and call out unresolved dependencies. Technical design must not replace the user-visible acceptance criteria.

For LLM or other probabilistic behavior, specify the user's task, supplied context and controls, expected output shape, meaningful variation, unsafe or low-confidence outcomes, and how the user can inspect, revise, reject, or retry the result. Put prompts, model choices, schemas, and evaluation mechanics in a linked technical design when needed. A sample response illustrates an intended interaction; it does not prove quality, safety, or runtime behavior.

## Visuals and evidence

For every UI journey, provide an indexed visual companion. Draw the screen and transition map first. Show the shared visual language, layout, typography, spacing, content, affordances, keyboard focus and accessibility. Supply a viewable mock for each proposed screen, distinct state and important moment, including supported desktop and phone layouts. Maintain a feature → story → state → visual index so every in-scope UI feature maps to the states that change what a person sees or can do. Include responsive, theme, or content variants only when they change the experience.

Label each visual artifact as one of:

- **Observed capture:** taken from a running product in a stated environment and date. It records only what is visible in that state; it does not prove why the state appeared or how other states behave.
- **Proposed design:** an intended future or illustrative UI. It is not evidence that the product already behaves that way.
- **Unresolved:** the screen or behavior is not known well enough; state the gap rather than filling it with a plausible mock.

For existing behavior, each meaningful UI state in the index needs an observed capture from the running product in that state, or an explicit unresolved gap with its impact. Identify the product revision/build, date, and any account/access mode or feature flags that affect the observation. Open each image and verify it shows the named feature and state. A capture of one state does not cover sibling states or the feature as a whole. Re-check captures against the current product before calling them current; retain stale images as dated history, never as present-state proof. If the state is unavailable, identify the missing proof. Do not claim a mock is runtime proof. For behavior over time, a still only proves its captured moment; add a sequence, transcript, or other suitable evidence when the transition matters.

For non-UI behavior, use prose, examples, and linked technical contracts as appropriate; do not manufacture a UI mock to represent invisible work. When auditing, distinguish documented intent, observed behavior, and verified runtime behavior.

## Suggested deliverable shape

Adapt names and depth to the repository. A compact deliverable can be one `USER_STORIES.md` with a visual companion. A larger one can have an index and separate journey documents.

1. Purpose, scope, audience, status, and known limitations.
2. How to read the document; terminology and evidence labels.
3. Journey map, including entry points and cross-journey transitions.
4. Stories grouped by user experience area, each with acceptance criteria and relevant links.
5. Visual companion or screen/state map where relevant.
6. Coverage and open questions: map requested or parent-spec areas to journeys/stories and UI features to states and visuals, or explicitly mark them unresolved or out of scope with a reason.
7. For substantial specs, a short methodology note explaining sources, evidence limits, and review performed.

Do not create placeholder files or indexes for form's sake. Keep links resolvable and list every deliverable document from the entry point.

## Work process

1. **Ground:** read the request, repository guidance, relevant existing specs, and product-specific companion instructions. Inspect code or running behavior only as needed to discover behavior; keep findings separate from assumptions.
2. **Map:** identify actors, goals, entry points, main journeys, meaningful branches, shared state, permissions, and failure/recovery paths. Prioritize the core journey and requested scope.
3. **Draft:** write journeys and observable acceptance criteria. Link technical design for implementation contracts that affect outcomes. Cross-link the relevant visual states, examples and criteria.
4. **Review:** check that every criterion can be evaluated, alternatives and failures are represented at the right depth, persistence/access rules are clear, and no proposed visual is presented as observed behavior. Reconcile conflicting sources or mark the point unresolved.
5. **Check rewritability.** Have an independent reader try to reconstruct the experience from the stories and opened visuals alone. Record what they inspected and a verdict of complete, partial or blocked with concrete gaps. In /se the same reader may do this during packet review. Mark an unavailable review pending.
6. **Reconcile.** Apply each correction across all affected stories, diagrams, descriptions, mocks and indexes. Later explicit decisions govern intended behavior. A dated capture records observed behavior at that time. Preserve discrepancies and honor user review before treating a proposal as accepted.
7. **Report:** summarize the artifact, coverage, assumptions, open questions, and evidence limits. In audit mode, give the verdict and prioritized gaps without claiming unperformed verification.

## Avoid

- Acceptance criteria that name functions, files, services, schemas, or internal processing instead of outcomes.
- Vague claims such as “works correctly” or “loads quickly” without a user-observable condition.
- Happy-path-only journeys where interruption, access, or failure would materially change the outcome.
- Treating an illustrative mock, stale screenshot, or test fixture as proof of shipped behavior.
- Mixing product experience with infrastructure tasks that do not change user outcomes; link a separate technical story or design when needed.
- Claiming coverage, runtime verification, or independent review that was not actually performed.
