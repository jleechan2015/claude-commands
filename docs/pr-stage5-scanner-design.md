# Read-only Stage 5 scanner

The optional scanner lists open GitHub pull requests and reports where an owner should check readiness. It uses the existing [owner nudger package](pr-owner-nudger.md) and ten-minute scheduler templates. The ordinary nudger stays the default.

## Run a scan

Use an authenticated GitHub CLI and a JSON configuration containing a `repos` list of `owner/repository` names. Existing nudger `targets` also work. Run the following command from the extracted package.

```bash
python3 scripts/pr_owner_nudger.py --config "$config" --stage5-scan
```

For scheduled reports, render into a staging directory. The scanner defaults to `pr-stage5-scanner` and the nudger to `pr-owner-nudger`. An explicit `--name` selects the files to replace. Choose `launchd` or `systemd` for the target host.

```bash
python3 scripts/render_pr_owner_nudger.py systemd --mode stage5-scan \
  --name pr-stage5-scanner --config "$config" --output "$stage" --apply
```

With `--apply`, the scanner requires `enabled` to be true. Both modes print JSON records. Neither mode sends messages, issues terminal commands to workers or merges changes. The renderer only writes the requested staging files.

## Interpret the report

- Review the head SHA, observed check state, production line estimate and reason. The fingerprint identifies repeated findings. The scanner keeps no delivery ledger.
- Open drafts, failing checks and conflicts do not qualify as candidates. Explicit hold markers, sensitive labels, incomplete file or label inventories and changes above 150 estimated production lines call for human inspection.
- A missing readiness record can result in a waiting period after the last commit. The default is 15 minutes. Set `review_idle_minutes` to zero for immediate reporting.
- An editable readiness record can identify a review candidate. The owner must independently verify current head, approvals, evidence, holds, sensitive scope and merge authority. Free text cannot grant permission.
- A fetch error leaves that repository unverified. Other repositories can still report results.
