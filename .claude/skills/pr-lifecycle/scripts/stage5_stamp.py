#!/usr/bin/env python3
"""Stage 5 closing-stamp packet sealer, provenance preflight, and guarded publisher.

Stdlib-only helper for `.claude/skills/pr-lifecycle/final-approval.md`.
All subprocess invocations use `shell=False` and explicit timeouts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable

GH_ENV = {
    "GH_PROMPT_DISABLED": "1",
    "GH_NO_UPDATE_NOTIFIER": "1",
    "GH_PAGER": "",
}
MARKER_NAMES = ("pr-final-stamp", "pr-final-stage", "pr-closing-review-gist")
ALLOWED_STAGE_LINES = ("Final status: WITHHELD", "Final status: FINAL_READY")
MAX_PR_BODY_LEN = 65536
MAX_RECEIPT_CHARS = 2300
DEFAULT_TIMEOUT = 60

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
EVIDENCE_LINE_RE = re.compile(r"\*\*Evidence\*\*:\s*(.*)")
EVIDENCE_VALUE_RE = re.compile(
    r"^(https?://\S+)\s*\(head\s+([0-9a-fA-F]{7,40})\)(?:\s|$)"
)
HEX_TOKEN_RE = re.compile(r"\b([0-9a-fA-F]{7,40})\b")
TRUNCATED_SHA256_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:[A-Za-z0-9_]*sha[-_]?256|digest)\b[`\"']?[\s:=]+[`\"']?"
    r"([0-9a-fA-F]{6,63})(\.\.\.|…)?(?![0-9a-fA-F])",
    re.IGNORECASE,
)
LOCAL_PATH_RE = re.compile(
    r"(?:^|[\s(`'\"\[])(/(?:Users|home|Volumes|tmp)/)",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
VISUAL_HEADING_RE = re.compile(r"^###\s+Reviewer visual findings\s*$", re.IGNORECASE)
ANY_HEADING_RE = re.compile(r"^#{1,3}\s+")
TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$")

GhRunner = Callable[..., bytes]
GitRunner = Callable[..., bytes]


def _run_cmd(
    argv: list[str],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    env_extra: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> bytes:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    result = subprocess.run(
        argv,
        shell=False,
        check=True,
        capture_output=True,
        timeout=timeout,
        env=env,
        input=input_bytes,
    )
    return result.stdout


def default_gh_runner(
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> bytes:
    return _run_cmd(
        ["gh", *args],
        timeout=timeout,
        env_extra=GH_ENV,
        input_bytes=input_bytes,
    )


def default_git_runner(
    git_dir: str | Path,
    args: list[str],
    *,
    timeout: int = DEFAULT_TIMEOUT,
) -> bytes:
    return _run_cmd(["git", "-C", str(git_dir), *args], timeout=timeout)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def parse_and_strip_markers(body: str) -> tuple[str, dict[str, int], dict[str, list[str]]]:
    """Strip excluded final-approval marker blocks in one pass.

    Raises ValueError for duplicate, nested, unmatched, or malformed blocks.
    """
    begin_map = {f"<!-- {name}:begin -->": name for name in MARKER_NAMES}
    end_map = {f"<!-- {name}:end -->": name for name in MARKER_NAMES}
    counts = {name: 0 for name in MARKER_NAMES}
    blocks: dict[str, list[str]] = {}
    out_lines: list[str] = []

    active_name: str | None = None
    active_lines: list[str] = []

    for line in body.split("\n"):
        stripped = line.rstrip("\r")
        if stripped in begin_map:
            name = begin_map[stripped]
            if active_name is not None:
                raise ValueError(
                    f"Nested marker: '{name}:begin' inside '{active_name}'"
                )
            if counts[name] >= 1:
                raise ValueError(f"Duplicate marker block: '{name}'")
            counts[name] += 1
            active_name = name
            active_lines = []
            continue
        if stripped in end_map:
            name = end_map[stripped]
            if active_name != name:
                raise ValueError(
                    f"Unmatched end marker: '{name}:end' (active: {active_name})"
                )
            blocks[name] = active_lines
            active_name = None
            active_lines = []
            continue
        if active_name is not None:
            active_lines.append(line)
        else:
            out_lines.append(line)

    if active_name is not None:
        raise ValueError(f"Unclosed marker block: '{active_name}'")

    if "pr-final-stage" in blocks:
        inner = blocks["pr-final-stage"]
        if len(inner) != 1 or inner[0].rstrip("\r") not in ALLOWED_STAGE_LINES:
            raise ValueError(
                "pr-final-stage block must contain exactly one line: "
                "'Final status: WITHHELD' or 'Final status: FINAL_READY'"
            )

    return "\n".join(out_lines), counts, blocks


def compute_claim_sha256(body: str) -> tuple[str, dict[str, int], dict[str, list[str]]]:
    stripped, counts, blocks = parse_and_strip_markers(body)
    return _sha256_text(stripped), counts, blocks


def _flatten_pages(raw_json: bytes, list_key: str | None = None) -> list[dict]:
    data = json.loads(raw_json.decode("utf-8"))
    if isinstance(data, dict):
        items = data.get(list_key, []) if list_key else [data]
        return list(items) if isinstance(items, list) else []
    if not isinstance(data, list):
        return []
    out: list[dict] = []
    for entry in data:
        if isinstance(entry, dict) and list_key:
            page_items = entry.get(list_key, [])
            if isinstance(page_items, list):
                out.extend(page_items)
        elif isinstance(entry, list):
            out.extend(item for item in entry if isinstance(item, dict))
        elif isinstance(entry, dict):
            out.append(entry)
    return out


def _fetch_required_contexts(
    repo: str, base_branch: str, gh_runner: GhRunner
) -> list[str]:
    try:
        raw = gh_runner(
            ["api", f"repos/{repo}/branches/{base_branch}/protection/required_status_checks"]
        )
        data = json.loads(raw.decode("utf-8"))
        contexts = data.get("contexts", []) if isinstance(data, dict) else []
        return [str(c) for c in contexts]
    except Exception:
        pass
    try:
        raw = gh_runner(["api", f"repos/{repo}/rules/branches/{base_branch}"])
        rules = json.loads(raw.decode("utf-8"))
        contexts: list[str] = []
        if isinstance(rules, list):
            for rule in rules:
                if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                    params = rule.get("parameters") or {}
                    for check in params.get("required_status_checks", []):
                        ctx = check.get("context") if isinstance(check, dict) else None
                        if ctx:
                            contexts.append(str(ctx))
        return contexts
    except Exception:
        return []


def _write_sha256sums(out_dir: Path) -> str:
    entries: list[str] = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(out_dir).as_posix()
        if rel == "SHA256SUMS":
            continue
        digest = _sha256_bytes(path.read_bytes())
        entries.append(f"{digest}  {rel}")
    content = "\n".join(entries) + ("\n" if entries else "")
    sums_path = out_dir / "SHA256SUMS"
    sums_path.write_text(content, encoding="utf-8")
    return _sha256_text(content)


def pack_packet(
    *,
    repo: str,
    pr_number: int,
    out_dir: Path,
    git_dir: Path,
    base: str | None = None,
    head: str | None = None,
    spec_path: str | None = None,
    prod_paths: list[str] | None = None,
    base_branch: str | None = None,
    extra_files: list[Path] | None = None,
    gh_runner: GhRunner = default_gh_runner,
    git_runner: GitRunner = default_git_runner,
) -> dict:
    """Build a sealed Stage 5 closing-review packet directory."""
    pr_data = json.loads(
        gh_runner(["api", f"repos/{repo}/pulls/{pr_number}"]).decode("utf-8")
    )
    live_head = pr_data["head"]["sha"]
    live_base = pr_data["base"]["sha"]
    resolved_base_branch = base_branch or pr_data["base"].get("ref") or "main"
    if head and head != live_head:
        raise ValueError(f"Requested head {head} != live PR head {live_head}")
    resolved_head = head or live_head
    resolved_base = base or live_base
    body = pr_data.get("body") or ""

    claim_sha, marker_counts, _ = compute_claim_sha256(body)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "receipts").mkdir(exist_ok=True)

    raw_txt = git_runner(
        git_dir, ["diff", "--raw", "--no-abbrev", resolved_base, resolved_head]
    )
    full_diff = git_runner(
        git_dir, ["diff", "--full-index", "--binary", resolved_base, resolved_head]
    )
    plain_diff = git_runner(git_dir, ["diff", resolved_base, resolved_head])
    prod_args = ["diff", "-W", "--full-index", resolved_base, resolved_head]
    if prod_paths:
        prod_args.extend(["--", *prod_paths])
    prod_diff = git_runner(git_dir, prod_args)

    (out_dir / "raw.txt").write_bytes(raw_txt)
    (out_dir / "full.diff").write_bytes(full_diff)
    (out_dir / "prod-functions.diff").write_bytes(prod_diff)

    if spec_path and spec_path != "-":
        spec_bytes = git_runner(git_dir, ["show", f"{resolved_head}:{spec_path}"])
        (out_dir / "spec.md").write_bytes(spec_bytes)

    if extra_files:
        for src in extra_files:
            shutil.copy2(src, out_dir / src.name)

    with open(out_dir / "body.md", "w", encoding="utf-8", newline="") as fh:
        fh.write(body)

    checks_raw = gh_runner(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repo}/commits/{resolved_head}/check-runs?per_page=100",
        ]
    )
    check_runs = _flatten_pages(checks_raw, list_key="check_runs")
    tsv_lines = []
    check_summary: dict[str, int] = {}
    for run in check_runs:
        name = str(run.get("name") or "")
        status = str(run.get("status") or "")
        conclusion = str(run.get("conclusion") or "")
        completed_at = str(run.get("completed_at") or "")
        html_url = str(run.get("html_url") or "")
        tsv_lines.append("\t".join((name, status, conclusion, completed_at, html_url)))
        key = f"{status}:{conclusion or 'none'}"
        check_summary[key] = check_summary.get(key, 0) + 1
    (out_dir / "check-runs.tsv").write_text(
        "\n".join(tsv_lines) + ("\n" if tsv_lines else ""), encoding="utf-8"
    )

    required_contexts = _fetch_required_contexts(repo, resolved_base_branch, gh_runner)
    (out_dir / "required-contexts.txt").write_text(
        "\n".join(required_contexts) + ("\n" if required_contexts else ""),
        encoding="utf-8",
    )

    render_payload = json.dumps(
        {"text": body, "mode": "gfm", "context": repo}
    ).encode("utf-8")
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        tf.write(render_payload)
        render_input = Path(tf.name)
    try:
        rendered_html = gh_runner(["api", "markdown", "--input", str(render_input)])
    finally:
        render_input.unlink(missing_ok=True)
    rendered_text = rendered_html.decode("utf-8", errors="replace")
    rendered_check = {
        "status": "ok",
        "context": repo,
        "html_sha256": _sha256_bytes(rendered_html),
        "html_length": len(rendered_text),
        "img_count": len(re.findall(r"<img\b", rendered_text, re.IGNORECASE)),
        "video_count": len(re.findall(r"<video\b", rendered_text, re.IGNORECASE)),
    }
    (out_dir / "rendered-check.json").write_text(
        json.dumps(rendered_check, indent=2) + "\n", encoding="utf-8"
    )

    comments_raw = gh_runner(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repo}/issues/{pr_number}/comments?per_page=100",
        ]
    )
    comments = _flatten_pages(comments_raw)
    comments_snapshot = [
        {
            "id": c.get("id"),
            "user": (c.get("user") or {}).get("login"),
            "created_at": c.get("created_at"),
            "updated_at": c.get("updated_at"),
            "html_url": c.get("html_url"),
            "body_sha256": _sha256_text(c.get("body") or ""),
            "body": c.get("body") or "",
        }
        for c in comments
    ]
    (out_dir / "comments.json").write_text(
        json.dumps(comments_snapshot, indent=2) + "\n", encoding="utf-8"
    )

    reviews_raw = gh_runner(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{repo}/pulls/{pr_number}/reviews?per_page=100",
        ]
    )
    reviews = _flatten_pages(reviews_raw)
    reviews_snapshot = [
        {
            "id": r.get("id"),
            "user": (r.get("user") or {}).get("login"),
            "state": r.get("state"),
            "commit_id": r.get("commit_id"),
            "submitted_at": r.get("submitted_at"),
            "html_url": r.get("html_url"),
            "body_sha256": _sha256_text(r.get("body") or ""),
            "body": r.get("body") or "",
        }
        for r in reviews
    ]
    (out_dir / "reviews.json").write_text(
        json.dumps(reviews_snapshot, indent=2) + "\n", encoding="utf-8"
    )

    diff_sha256 = _sha256_bytes(full_diff)
    diff_sha256_plain = _sha256_bytes(plain_diff)
    pr_meta = {
        "number": pr_data.get("number"),
        "state": pr_data.get("state"),
        "draft": pr_data.get("draft"),
        "mergeable": pr_data.get("mergeable"),
        "mergeable_state": pr_data.get("mergeable_state"),
        "title": pr_data.get("title"),
        "head": resolved_head,
        "base": resolved_base,
        "base_ref": resolved_base_branch,
        "labels": [l.get("name") for l in pr_data.get("labels") or []],
        "claim_sha256": claim_sha,
        "diff_sha256": diff_sha256,
        "diff_sha256_plain": diff_sha256_plain,
        "body_length": len(body),
        "marker_counts": marker_counts,
        "check_summary": check_summary,
    }
    (out_dir / "pr.json").write_text(
        json.dumps(pr_meta, indent=2) + "\n", encoding="utf-8"
    )

    sums_digest = _write_sha256sums(out_dir)
    return {**pr_meta, "sha256sums_digest": sums_digest, "out_dir": str(out_dir)}


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _check_visual_findings(body: str, head: str) -> list[str]:
    errors: list[str] = []
    requires_visual = "visual findings required" in body.lower()
    lines = [line.rstrip("\r") for line in body.split("\n")]
    section_start: int | None = None
    for idx, line in enumerate(lines):
        if VISUAL_HEADING_RE.match(line.strip()):
            section_start = idx + 1
            break

    if section_start is None:
        if requires_visual:
            errors.append(
                "Body declares 'Visual findings required' but lacks "
                "'### Reviewer visual findings' section"
            )
        return errors

    section_lines: list[str] = []
    for line in lines[section_start:]:
        if ANY_HEADING_RE.match(line.strip()) or line.strip().startswith(
            "<!-- pr-final-"
        ):
            break
        section_lines.append(line)

    # Parse markdown tables inside the section.
    data_rows = 0
    i = 0
    while i < len(section_lines):
        if (
            "|" in section_lines[i]
            and i + 1 < len(section_lines)
            and TABLE_SEP_RE.match(section_lines[i + 1].strip())
        ):
            headers = _split_table_row(section_lines[i])
            head_cols = [
                c_idx
                for c_idx, h in enumerate(headers)
                if re.search(r"\b(?:head|reviewed)\b", h, re.IGNORECASE)
                and not re.search(r"\bbase\b", h, re.IGNORECASE)
            ]
            i += 2
            while i < len(section_lines) and "|" in section_lines[i]:
                row_text = section_lines[i].strip()
                if not row_text:
                    break
                cells = _split_table_row(row_text)
                data_rows += 1
                if head_cols:
                    for col in head_cols:
                        cell = cells[col] if col < len(cells) else ""
                        cleaned = cell.strip("` ").lower()
                        if cleaned != head.lower():
                            errors.append(
                                f"Visual findings row {data_rows} column "
                                f"'{headers[col]}' has '{cell}', expected exact head {head}"
                            )
                else:
                    shas = [m.lower() for m in HEX_TOKEN_RE.findall(row_text)]
                    if head.lower() not in shas:
                        errors.append(
                            f"Visual findings row {data_rows} does not cite exact head {head}"
                        )
                i += 1
        else:
            i += 1

    if data_rows == 0:
        errors.append(
            "'### Reviewer visual findings' section has no markdown table data rows"
        )
    return errors


def _find_truncated_sha256(text: str, source: str) -> list[str]:
    errors: list[str] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for match in TRUNCATED_SHA256_RE.finditer(line):
            token = match.group(1)
            # Require at least one digit so plain English words (e.g. 'facade') never trigger.
            if not re.search(r"[0-9]", token):
                continue
            errors.append(
                f"Truncated SHA-256 digest in {source}:{lineno}: '{match.group(0).strip()}'"
            )
    return errors


def run_preflight(
    *,
    body: str,
    head: str,
    receipt: str | None = None,
    comments: list[dict] | None = None,
) -> dict:
    """Run deterministic Stage 5 provenance checks before calling the cold reviewer."""
    checks: dict[str, list[str]] = {
        "evidence_marker": [],
        "marker_state": [],
        "visual_findings": [],
        "sha256_full": [],
        "receipt": [],
    }

    if not SHA40_RE.match(head.lower()):
        checks["evidence_marker"].append(
            f"Expected 40-char hex head SHA, got '{head}'"
        )

    # (a) Evidence marker for exact head
    evidence_matches = 0
    for lineno, line in enumerate(body.splitlines(), start=1):
        m = EVIDENCE_LINE_RE.search(line)
        if not m:
            continue
        evidence_matches += 1
        tail = m.group(1).strip()
        vm = EVIDENCE_VALUE_RE.match(tail)
        if not vm:
            checks["evidence_marker"].append(
                f"Malformed **Evidence** marker at body:{lineno}: '{line.strip()}'"
            )
            continue
        cited_sha = vm.group(2).lower()
        if cited_sha != head.lower():
            checks["evidence_marker"].append(
                f"**Evidence** marker at body:{lineno} cites head '{cited_sha}', expected '{head}'"
            )
    if evidence_matches == 0:
        checks["evidence_marker"].append(
            f"Missing '**Evidence**: <url> (head {head})' marker in PR body"
        )

    # (b) pr-final-stage WITHHELD and 0 pr-final-stamp blocks
    try:
        _, counts, blocks = parse_and_strip_markers(body)
        if counts["pr-final-stage"] != 1:
            checks["marker_state"].append(
                f"Expected exactly 1 pr-final-stage block, found {counts['pr-final-stage']}"
            )
        else:
            stage_line = blocks["pr-final-stage"][0].rstrip("\r")
            if stage_line != "Final status: WITHHELD":
                checks["marker_state"].append(
                    f"Expected 'Final status: WITHHELD', found '{stage_line}'"
                )
        if counts["pr-final-stamp"] != 0:
            checks["marker_state"].append(
                f"Expected 0 pr-final-stamp blocks before stamp, found {counts['pr-final-stamp']}"
            )
    except ValueError as exc:
        checks["marker_state"].append(str(exc))

    # (c) Visual findings reviewed-head SHA check
    checks["visual_findings"].extend(_check_visual_findings(body, head))

    # (d) No truncated SHA-256 digests in body, receipt, or comments
    checks["sha256_full"].extend(_find_truncated_sha256(body, "body"))
    if receipt is not None:
        checks["sha256_full"].extend(_find_truncated_sha256(receipt, "receipt"))
    if comments:
        for comment in comments:
            cid = comment.get("id", "?")
            checks["sha256_full"].extend(
                _find_truncated_sha256(comment.get("body") or "", f"comment:{cid}")
            )

    # (e) Optional receipt validation
    if receipt is not None:
        if len(receipt) > MAX_RECEIPT_CHARS:
            checks["receipt"].append(
                f"Receipt length {len(receipt)} exceeds max {MAX_RECEIPT_CHARS} chars"
            )
        for lineno, line in enumerate(receipt.splitlines(), start=1):
            for pm in LOCAL_PATH_RE.finditer(line):
                checks["receipt"].append(
                    f"Receipt contains local absolute path at line {lineno}: '{pm.group(1)}'"
                )
            for em in EMAIL_RE.finditer(line):
                checks["receipt"].append(
                    f"Receipt contains email address at line {lineno}: '{em.group(0)}'"
                )
        expected_suffix = f"FINAL APPROVAL at {head}"
        if not receipt.rstrip().endswith(expected_suffix):
            checks["receipt"].append(
                f"Receipt must end with '{expected_suffix}'"
            )

    passed = all(not errs for errs in checks.values())
    return {"passed": passed, "head": head, "checks": checks}


def publish_stamp(
    *,
    repo: str,
    pr_number: int,
    head: str,
    claim_sha: str,
    receipt_text: str,
    mode: str,
    payload_out: Path | None = None,
    sleep_seconds: float = 2.0,
    gh_runner: GhRunner = default_gh_runner,
) -> dict:
    """Guarded two-step publish for Stage 5 receipt and FINAL_READY transition."""
    if mode not in ("receipt", "final-ready"):
        raise ValueError(f"Unsupported mode: {mode}")
    if not SHA40_RE.match(head):
        raise ValueError(f"Invalid 40-char head SHA: {head}")
    if not SHA64_RE.match(claim_sha):
        raise ValueError(f"Invalid 64-char claim SHA-256: {claim_sha}")

    def _fetch_pr() -> dict:
        return json.loads(
            gh_runner(["api", f"repos/{repo}/pulls/{pr_number}"]).decode("utf-8")
        )

    pr = _fetch_pr()
    body = pr.get("body") or ""
    actual_claim, counts, blocks = compute_claim_sha256(body)
    if pr.get("state") != "open":
        raise RuntimeError(f"PR #{pr_number} is not open (state={pr.get('state')})")
    if pr["head"]["sha"] != head:
        raise RuntimeError(
            f"PR head mismatch: live={pr['head']['sha']} expected={head}"
        )
    if actual_claim != claim_sha:
        raise RuntimeError(
            f"claim_sha256 mismatch: live={actual_claim} expected={claim_sha}"
        )
    if counts["pr-final-stage"] != 1:
        raise RuntimeError(
            f"Expected exactly 1 pr-final-stage block, found {counts['pr-final-stage']}"
        )

    eol = "\r\n" if "<!-- pr-final-stage:end -->\r\n" in body else "\n"
    stamp_block = (
        f"<!-- pr-final-stamp:begin -->{eol}"
        f"{receipt_text}{eol}"
        f"<!-- pr-final-stamp:end -->"
    )
    if mode == "receipt":
        if counts["pr-final-stamp"] != 0:
            raise RuntimeError(
                f"Expected 0 pr-final-stamp blocks in receipt mode, found {counts['pr-final-stamp']}"
            )
        stage_line = blocks["pr-final-stage"][0].rstrip("\r")
        if stage_line != "Final status: WITHHELD":
            raise RuntimeError(
                f"Expected 'Final status: WITHHELD', found '{stage_line}'"
            )
        stage_end = "<!-- pr-final-stage:end -->"
        if body.count(stage_end) != 1:
            raise RuntimeError("Expected exactly one pr-final-stage:end marker")
        new_body = body.replace(stage_end, f"{stage_end}{eol}{stamp_block}", 1)
    else:
        if counts["pr-final-stamp"] != 1 or stamp_block not in body:
            raise RuntimeError(
                "Attempt identity check failed: exact pr-final-stamp receipt block not present"
            )
        withheld_block = (
            f"<!-- pr-final-stage:begin -->{eol}"
            f"Final status: WITHHELD{eol}"
            f"<!-- pr-final-stage:end -->"
        )
        if body.count(withheld_block) != 1:
            raise RuntimeError("Expected exact single Final status: WITHHELD block")
        new_body = body.replace(
            withheld_block, withheld_block.replace("WITHHELD", "FINAL_READY", 1), 1
        )

    if len(new_body) >= MAX_PR_BODY_LEN:
        raise RuntimeError(
            f"Updated PR body length {len(new_body)} exceeds GitHub limit {MAX_PR_BODY_LEN}"
        )
    new_claim, _, _ = compute_claim_sha256(new_body)
    if new_claim != claim_sha:
        raise RuntimeError(
            f"Updated claim_sha256 drifted: {new_claim} != {claim_sha}"
        )

    cleanup_path: Path | None = None
    if payload_out is None:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".json", delete=False
        ) as tf:
            json.dump({"body": new_body}, tf)
            payload_path = Path(tf.name)
            cleanup_path = payload_path
    else:
        payload_path = payload_out
        payload_path.write_text(json.dumps({"body": new_body}), encoding="utf-8")

    try:
        latest = _fetch_pr()
        if (
            latest.get("body") != body
            or latest["head"]["sha"] != head
            or latest.get("state") != "open"
        ):
            raise RuntimeError("PR moved before PATCH; aborting without write")

        gh_runner(
            [
                "api",
                "-X",
                "PATCH",
                f"repos/{repo}/pulls/{pr_number}",
                "--input",
                str(payload_path),
            ]
        )
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)
        after = _fetch_pr()
        if after.get("body") != new_body or after["head"]["sha"] != head:
            raise RuntimeError("Post-PATCH readback mismatch")
        readback_claim, _, _ = compute_claim_sha256(after["body"])
        if readback_claim != claim_sha:
            raise RuntimeError(
                f"Post-PATCH claim_sha256 mismatch: {readback_claim} != {claim_sha}"
            )
    finally:
        if cleanup_path is not None:
            cleanup_path.unlink(missing_ok=True)

    return {
        "mode": mode,
        "head": head,
        "claim_sha256": readback_claim,
        "receipt_sha256": _sha256_text(receipt_text),
        "body_length": len(new_body),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    pack_p = sub.add_parser("pack", help="Seal a Stage 5 closing-review packet")
    pack_p.add_argument("--repo", required=True)
    pack_p.add_argument("--pr", required=True, type=int)
    pack_p.add_argument("--out", required=True, type=Path)
    pack_p.add_argument("--git-dir", default=Path("."), type=Path)
    pack_p.add_argument("--base")
    pack_p.add_argument("--head")
    pack_p.add_argument("--spec")
    pack_p.add_argument("--base-branch")
    pack_p.add_argument("--prod-paths", nargs="*", default=[])
    pack_p.add_argument("--extra-files", nargs="*", type=Path, default=[])
    pack_p.add_argument("--json", action="store_true")

    pre_p = sub.add_parser(
        "preflight", help="Run deterministic provenance checks before cold review"
    )
    src = pre_p.add_mutually_exclusive_group(required=True)
    src.add_argument("--body", type=Path)
    src.add_argument("--packet", type=Path)
    pre_p.add_argument("--head")
    pre_p.add_argument("--receipt", type=Path)
    pre_p.add_argument("--comments", type=Path)
    pre_p.add_argument("--json", action="store_true")

    pub_p = sub.add_parser(
        "publish", help="Guarded two-step publish (receipt -> final-ready)"
    )
    pub_p.add_argument("--repo", required=True)
    pub_p.add_argument("--pr", required=True, type=int)
    pub_p.add_argument("--head", required=True)
    pub_p.add_argument("--claim-sha", required=True)
    pub_p.add_argument("--receipt", required=True, type=Path)
    pub_p.add_argument("--mode", required=True, choices=("receipt", "final-ready"))
    pub_p.add_argument("--out", type=Path)
    pub_p.add_argument("--sleep-seconds", type=float, default=2.0)
    pub_p.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "pack":
        meta = pack_packet(
            repo=args.repo,
            pr_number=args.pr,
            out_dir=args.out,
            git_dir=args.git_dir,
            base=args.base,
            head=args.head,
            spec_path=args.spec,
            prod_paths=args.prod_paths,
            base_branch=args.base_branch,
            extra_files=args.extra_files,
        )
        if args.json:
            print(json.dumps(meta, indent=2))
        else:
            print(f"claim_sha256 {meta['claim_sha256']}")
            print(f"diff_sha256 {meta['diff_sha256']}")
            print(f"diff_sha256_plain {meta['diff_sha256_plain']}")
            print(f"head {meta['head']}")
            print(f"base {meta['base']}")
            print(f"mergeable_state {meta['mergeable_state']}")
            print(f"body_length {meta['body_length']}")
            print(f"sha256sums_digest {meta['sha256sums_digest']}")
            for key, count in sorted(meta["check_summary"].items()):
                print(f"checks {key} {count}")
        return 0

    if args.command == "preflight":
        comments_data: list[dict] | None = None
        if args.packet:
            body_text = (args.packet / "body.md").read_text(encoding="utf-8")
            pr_meta = json.loads((args.packet / "pr.json").read_text(encoding="utf-8"))
            head = args.head or pr_meta["head"]
            comments_path = args.comments or (args.packet / "comments.json")
            if comments_path.is_file():
                comments_data = json.loads(comments_path.read_text(encoding="utf-8"))
        else:
            if not args.head:
                parser.error("--head is required when using --body")
            body_text = args.body.read_text(encoding="utf-8")
            head = args.head
            if args.comments and args.comments.is_file():
                comments_data = json.loads(args.comments.read_text(encoding="utf-8"))

        receipt_text = (
            args.receipt.read_text(encoding="utf-8") if args.receipt else None
        )
        result = run_preflight(
            body=body_text,
            head=head,
            receipt=receipt_text,
            comments=comments_data,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            for name, errs in result["checks"].items():
                status = "PASS" if not errs else "FAIL"
                print(f"{status} {name}")
                for err in errs:
                    print(f"  - {err}")
        return 0 if result["passed"] else 1

    if args.command == "publish":
        receipt_text = args.receipt.read_text(encoding="utf-8")
        result = publish_stamp(
            repo=args.repo,
            pr_number=args.pr,
            head=args.head,
            claim_sha=args.claim_sha,
            receipt_text=receipt_text,
            mode=args.mode,
            payload_out=args.out,
            sleep_seconds=args.sleep_seconds,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(
                f"{result['mode']} written; claim_sha256={result['claim_sha256']} "
                f"receipt_sha256={result['receipt_sha256']} len={result['body_length']}"
            )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
