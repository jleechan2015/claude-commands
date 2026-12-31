# Experiments inside a roadmap

Use a bounded experiment only when a material mechanism or metric is uncertain. For a clear feature, use its acceptance criteria directly.

1. State one falsifiable question and user outcome. Pin the baseline source/tree, evaluator digest, matched input IDs, conditions, duration/cost limits, metric direction, minimum useful change, regression checks and stop rule. Separate development inputs from untouched final inputs.
2. Change one cause in an isolated candidate. Preserve the evaluator and record every result, including invalid calls, fallback, missing observations, noise and crashes. Recompute conclusions from raw evidence. Compare the same exposure and opportunities; never count missing evidence as success.
3. Record keep, discard or inconclusive with the next action. Retain the prior verified version. An offline win is a lead for ordinary product verification, never production proof.
4. Distinguish observed outcomes from proxies and state what the evidence cannot establish. Preserve critical journeys and check their baseline under matching conditions before promotion.

## Recursive method comparison

Use a fresh private directory on a host with Python 3.10+ and POSIX file locks. From this skill's directory, run the following in an authorized workspace. The example creates a deliberately correlated arithmetic fixture to exercise the selection path. Its scores have no predictive value for a product.

```bash
set -eu
python3 -B scripts/runtime.py improve example > "$OUTPUT_ROOT/example.json"
python3 -B scripts/runtime.py improve run "$OUTPUT_ROOT/trial" "$OUTPUT_ROOT/example.json"
python3 -B scripts/runtime.py improve verify "$OUTPUT_ROOT/trial"
```

The inputs are plain JSON. In `local` mode the example generates calibration points, fits one hypothesis per task, checks additional inputs, and replays each candidate on other inputs. The method controls the rule ranking, probe and next exploration order. The parent produces two successors. Both rotate or reverse its ranking and flip the probe and exploration order. Only the feedback successor reorders the hypotheses by calibration failures. Neutral replaces the serialized observations with the same byte length of blank input. Neither gets a test label during generation.

For your own archived results, use `recorded` mode. Keep data and any export logic in the target repository. Supply exactly these four keys.

- `mode` is `"recorded"`.
- `method` resembles `{"rank":["baseline","trace","contrast"],"probe":1,"mutation":"rotate"}`. Use three or more distinct strategy IDs. Probe is 1 or −1, mutation is rotate or reverse. The probe cannot change a recorded action.
- `feedback` is two nonempty arrays of public calibration rows, one per generation.
- `banks` is two arrays of 12 separate evaluation rows, one array per generation. Never use protected or still-sealed inputs. No family or candidate identifier may recur in this file.

Every row has a string `family` and a `results` object with one result for every strategy. A result looks like `{"candidate":"case-1/trace","replay":"case-1/trace","baseline_red":true,"candidate_pass":true,"verified_pass":true,"protected":true}`. Use the same artifact ID for independent replay of that exact candidate. The operator must establish provenance, independent execution, comparable budgets and task independence before interpreting results. This offline program does not authenticate those assertions. Calibrate using all strategies, then replay only the first-ranked strategy in each arm on each matched case. Keep failures. Never fabricate counterfactual rows for an incomplete log.

Before proposing any methods, every recorded result in calibration and both banks is checked, including strategies that selection would not replay. Candidate and replay IDs must match, the baseline must be red, pass and replay outcomes must agree, and protected behavior must pass. The replay records the first invalid verdict with zero evaluations. A consistent loss remains valid data. This validation does not change which strategy is selected or how many evaluations are counted.

Matching failure on both attempts is an observed loss or tie. An identity conflict, incomplete proof, disagreement or a protected regression stops the run when encountered. For each control require at least three net wins over twelve pairs and a one-sided exact sign tail at most 0.0125. Keep all ties in the denominator. These are experimental settings for two controls and two transitions. They are not general product gates. Only an eligible child supplies the parent of the next generation. Report the last accepted recipe on a tie.

The new directory claims exclusive ownership. All three opportunities are reserved before evaluating a family. Never use an interrupted directory again. Verify a closed directory to replay the deterministic journal after installation. A changed program or changed report requires fresh work. A new directory can repeat public fixtures, but repetitions add no independent evidence. A zero exit reports a consistent result. Inspect `state` and the paired counts. Even two successful transitions authorize no release or live experiment.
