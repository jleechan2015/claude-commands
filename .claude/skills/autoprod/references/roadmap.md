# Product roadmap reference

Every roadmap item describes a user journey and its verified state, not only an internal task or source revision.

## Principles

1. Prefer vertical delivery: real input, expected visible result, persistence/recovery where relevant, scoped checks, repository-required review, authorized promotion and live smoke.
2. Keep experiments separate from release claims. An offline result can nominate a candidate but cannot establish production success.
3. Keep local checks, CI, deployment and live smoke as distinct receipts with source identity and time.
4. Preserve deferred, blocked, failed and retired items with a dated reason and recovery owner. Never erase a missed outcome to make the forecast look successful.
5. Keep parallel write scopes disjoint and one integration writer through live smoke.

## Suggested item fields

Track ID/priority, user friction, observable outcome, dependencies, owner/write scope, acceptance and regression constraints, evidence references, promotion path, and current receipt. Use the target repository's schema when it has one.

## Regression and delivery failure

When a protected journey regresses, mark the dependent item blocked and preserve the exact source, baseline/current conditions and evidence. The confirmed-regression protocol in [the skill](../SKILL.md#automatic-regression-discovery-and-recovery) dispatches `/harness --fix` automatically after independent reproduction. Keep unrelated lanes moving. Do not mark shipped until all required receipts and a later green regression audit exist.
