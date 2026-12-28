# Conversation ownership and PR preflight

**Outcome.** Give an authorized operator a single place to claim an existing
bot conversation and give a PR writer an early list of applicable work.

**Stories.** Two agents try to compose in the same conversation. Only one
should receive a ticket. A writer plans a model contract change, then discovers
another changed path. The second plan should identify the additional evidence.

**Non-goals.** No sender, authentication, external API, automatic takeover,
review waiver or automatic proof approval. This assumes trusted cooperating
operators using the same private configuration and POSIX filesystem.

**Acceptance.** A second request cannot replace a pending or uncertain attempt.
A wrong writer, changed payload or duplicate transition cannot authorize a send.
A completed marker returns its prior outcome. A changed path or content triggers
reassessment, including staged, unstaged, renamed, deleted and untracked files.

**Proof.** Exercise the command line against disposable local configurations
and local Git repositories. Race two markers, interrupt before confirmation,
retry and verify persisted state. Compare intended and actual paths, inspect
the advisory JSON and confirm no workspace mutation. Verify the installed
helper on a clean local profile. No external message or live credentials.

**Mock exemption.** Terminal and local file behavior only. No UI change.

**Risk.** A separate host or legacy sender may ignore the common owner.
Preserve that hold. Treat recommended checks as a starting point and review
unclassified paths against the consuming repository's actual policy.
