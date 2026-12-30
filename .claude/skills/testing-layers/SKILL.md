---
name: testing-layers
description: Pick how to test a change. Real, black-box user stories come first and the application itself is never mocked.
---

# Testing layers

Test the way a user would use the product. Drive the real application from the outside, as a player, client or browser does, and check what comes back. This skill sets the mock rules and picks the layer. `/4layer` owns the layer definitions and the order for reproducing a bug.

## Do not mock the application

Mocked tests have passed while real contracts were broken, methods were missing and shutdown leaked resources.

- Keep the application's own handlers, services, storage and UI real in every test above a unit test.
- Do not write tests that replace an internal server, HTTP endpoint, client or UI response with a hand-written dictionary, `Mock` or `MagicMock`. When a change touches a test like that, replace it with a real one or delete it.
- Replace only an outside dependency that the claim is not about, such as a paid model or a third-party service. Do it at the network boundary, so the application still builds and sends its real request. Use a recorded or authored reply, and say in the result what was replaced.
- When the claim is about a provider, sign-in, storage or model behavior, use the real one. The repository's rules on accounts, spending and allowed services still apply.
- If code can only be reached with a mock, test it through a public entry point one layer up.

## Start with a user story

A story is an ordered set of actions one person would take, such as sign in, create a project, add several items, close the app, return and see the same items.

- Start from a state a real user could be in. Create data through the application. Load it directly into storage only to stand in for a returning user's history.
- Take ids, tokens and page cursors from earlier responses.
- Check what the user can see, including after a reload or restart. Check stored data separately when the claim is about storage.
- Include a failure and a recovery where users will meet them, such as a lost connection followed by a retry.
- Calling a list of endpoints in a row is not a story. Single-request tests add detail around a story and do not replace it.

## Pick the layer

| Layer | Use it when | It does not prove |
|---|---|---|
| 1 · Unit | One calculation, schema or fixed rule decides the result. Pass plain values, with no mocks | That the parts work together |
| 2 · Real application | The result depends on modules working together, on storage or on a restart | What a remote client or browser sees |
| 3 · Scripted client or API | A client sees the result over HTTP or MCP, including sign-in, streaming and response shape | How it looks, or whether a person can find it |
| 4 · Browser or real player | The claim is about what appears on screen or whether someone can finish the task | Flows and devices that were not tried |

When behavior spans modules or reaches a user, write the story at layer 2 or 3 first. A fixed rule stays at layer 1. Use layer 4 for what only a screen or a person can show. Among layers that cross every boundary in the claim, use the cheapest. The number of files changed does not decide the layer.

## Decision matrix

| Question | If yes |
|---|---|
| Is this one fixed rule that gives the same result whatever the model says? | Layer 1 |
| Could the parts pass alone and still fail together? | Layer 2 or higher |
| Does a client depend on this response, stream or sign-in? | Layer 3 |
| Does the result depend on what a model really returns? | Layer 3 or 4 with the real model. A canned reply covers only how the server handles that reply |
| Does the claim mention the screen? | Layer 4 |
| Could the test pass without running the behavior? | Fix the test first. For a guard, confirm from the raw reply or the server log that the guard had something to block |

## Report the result

Record the command, revision, layer, result and anything that was replaced. `evidence-standards` decides which artifacts a claim needs. For how much testing a change needs, follow `pr-lifecycle` § Change-impact review and test depth. Follow the target repository's own test map, runners and stricter rules. `/end2end-testing` and `/tdd` cover how to write the tests.
