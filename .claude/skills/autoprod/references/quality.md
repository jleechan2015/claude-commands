# Keep the implementation small

Run `/ponytail` before design and again on the final diff. Identify the existing owner, search sibling callers and choose the first sufficient approach. Reuse one decision authority; do not duplicate a helper, guard or policy contract without evidence that the shared owner cannot serve the need.

Run `/cs` on the proposal and final pinned diff where the repository requires it. Record the four lane verdicts and concrete file/line evidence. Keep semantic product decisions with people and models; make code enforce mechanical identity, evidence, deduplication and bounded retry invariants.

Pin both sides of the diff and run the repository's relevant checks. Report additions and deletions by code, tests and docs when required. Explain necessary growth and any meaningful limitation. Every repair should trace to an observed failure and have a counterexample that would falsify the claimed fix. Verify the whole failure class, not just the first caller.
