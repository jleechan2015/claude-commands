# Select the first test by behavior

**Outcome.** Both command spellings lead to one protocol. Choose the smallest real path that can expose the reported failure.

**User story.** As a maintainer, I can test a discount calculation in isolation. When I investigate a duplicate charge, the test follows the order through storage, restart and retry.

**Scope.** Update the skill, the extended command and the skill digest. Keep the installer, access rules, evidence requirements and available runners unchanged.

**Acceptance.** A one-line change to a handler can require a real transaction test. A pure calculation split into helper files can still use a unit test. An external fixture may supply unrelated data only where allowed. A claim about a live provider needs that provider.

**Proof.** Validate the digest and command targets, render the table, check the shared installer against an isolated home, and check that both aliases resolve. Confirm the installer rejects a mismatched skill digest.

**Visual scope.** The change affects written instructions alone. A rendered Markdown table covers presentation.

**Risk.** A copied ladder can contradict the canonical skill. Keep dispatch separate from the testing rules. A successful internal test cannot establish live service behavior.
