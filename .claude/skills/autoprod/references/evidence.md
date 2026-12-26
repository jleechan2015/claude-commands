# Evidence and recovery

- Pin the full source identity, relevant environment/configuration, protocol version and evidence digest for every decision. Keep implementation tests, CI, deployment and live smoke as separate receipts.
- Keep an append-only record of goal, owner, parent/candidate, evidence references, verdicts, decision, next action and UTC times. Retry a transport only from its explicit failed receipt; never duplicate an uncertain send or external action.
- A live simulation or synthetic fixture proves only the behavior it actually exercises. Report provider absence, fallback, failed calls and missing observations separately. Do not treat them as a successful live result.
- On a confirmed regression, follow [the quality procedure](quality.md) and invoke `/harness --fix` through the durable dispatcher for registered journeys. The coordinator handles unregistered defects directly. Keep one writer for harness edits. Re-run the same journey under the same conditions; a later independent audit must verify green and non-reproduction. An intent, invocation or code diff is not a recovery receipt.
- Recovery dispatch is fingerprinted by journey ID, baseline evidence reference and verified recovery count. Allow at most three attempts only when dispatch definitively failed. Do not retry sent or unverified deliveries. At exhaustion record blocked; never promote while confirmed or unresolved.
- Do not clear an incident for missing evidence, changed conditions, noise or an incomplete reproduction. Keep these as unknown and name the smallest missing proof.
- Follow the target repository's review, promotion and recovery requirements. This skill grants no extra release authority. Preserve the last verified release and unrelated work when recovery is blocked.
