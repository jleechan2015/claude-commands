#!/usr/bin/env python3
"""Stage 5 closing-stamp packet sealer, provenance preflight, and guarded publisher.

Stdlib-only helper for `.claude/skills/pr-lifecycle/final-approval.md`.
All subprocess invocations use `shell=False` and explicit timeouts.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Callable

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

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

RESERVED_PACKET_FILES = frozenset(
    {
        "pr.json",
        "body.md",
        "raw.txt",
        "full.diff",
        "prod-functions.diff",
        "spec.md",
        "check-runs.tsv",
        "required-contexts.txt",
        "rendered-check.json",
        "comments.json",
        "reviews.json",
        "SHA256SUMS",
    }
)

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
EVIDENCE_LINE_RE = re.compile(r"\*\*Evidence\*\*:\s*(.*)")
EVIDENCE_VALUE_RE = re.compile(
    r"^(?:\[[^\]]+\]\((https?://[^)\s]+)\)|(https?://\S+))\s*\(head\s+([0-9a-fA-F]{7,40})\)\.?(?:\s|$)"
)
SHA256_FIELD_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:[A-Za-z0-9_]*sha[-_]?256)\b[`\"'*|\s:=]+[`\"'*|]*"
    r"([0-9a-fA-F]{4,})(\.\.\.|…)?(?![0-9a-fA-F])",
    re.IGNORECASE,
)
LOCAL_PATH_RE = re.compile(
    r"(?:^|[\s(`'\"\[=:,])(/(?:Users|home|Volumes|tmp|private/(?:tmp|var)|var/folders)/)",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
RETINA_ASSET_RE = re.compile(r"@[1-4]x\.(?:png|jpe?g|webp|gif)$", re.IGNORECASE)
VISUAL_HEADING_RE = re.compile(r"^###\s+Reviewer visual findings\s*$", re.IGNORECASE)
VISUAL_NEGATED_RE = re.compile(
    r"\bno\s+visual\s+findings\s+required\b|\bvisual\s+findings\s+required\s*[:=]\s*(?:no|false|n/a|none)\b",
    re.IGNORECASE,
)
ANY_HEADING_RE = re.compile(r"^#{1,3}\s+")
TABLE_SEP_RE = re.compile(r"^\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?$")
GIST_URL_RE = re.compile(r"^https://gist\.github\.com/[^\s/]+/[0-9a-fA-F]+")
HEX40_ANY_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])")
HEX64_ANY_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")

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
    return subprocess.run(
        argv,
        shell=False,
        check=True,
        capture_output=True,
        timeout=timeout,
        env=env,
        input=input_bytes,
    ).stdout


def default_gh_runner(
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> bytes:
    return _run_cmd(["gh", *args], timeout=timeout, env_extra=GH_ENV, input_bytes=input_bytes)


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


def _read_utf8_exact(path: Path) -> str:
    """Read UTF-8 without universal-newline translation so CRLF bytes survive."""
    return path.read_bytes().decode("utf-8")


def _validate_sha40(value: str, label: str) -> str:
    if not SHA40_RE.match(value):
        raise ValueError(f"Invalid 40-char lowercase hex {label}: '{value}'")
    return value


def _validate_sha64(value: str, label: str) -> str:
    if not SHA64_RE.match(value):
        raise ValueError(f"Invalid 64-char lowercase hex {label}: '{value}'")
    return value


def _validate_closing_gist_line(line: str) -> None:
    text = line.rstrip("\r").strip()
    if not text or not GIST_URL_RE.match(text):
        raise ValueError("pr-closing-review-gist must be one line starting with a gist URL")
    if len(HEX64_ANY_RE.findall(text)) < 2:
        raise ValueError(
            "pr-closing-review-gist must include original and sanitized 64-hex SHA-256 digests"
        )
    if not HEX40_ANY_RE.search(text):
        raise ValueError("pr-closing-review-gist must include the 40-hex reviewed head SHA")
    tokens = text.split()
    if len(tokens) < 6:
        raise ValueError(
            "pr-closing-review-gist must include URL, gist revision, head SHA, "
            "original SHA-256, sanitized SHA-256, and attribution"
        )


def parse_markers(
    body: str,
) -> tuple[str, dict[str, int], dict[str, dict]]:
    """Parse and strip excluded final-approval marker blocks in one pass.

    Returns (stripped_body, counts, block_info) where each block_info entry has:
      - start: line index of begin marker (inclusive)
      - end: line index of end marker (inclusive)
      - lines: raw inner lines between markers
    Raises ValueError on duplicate, nested, unmatched, unclosed, or malformed blocks.
    """
    begin_map = {f"<!-- {name}:begin -->": name for name in MARKER_NAMES}
    end_map = {f"<!-- {name}:end -->": name for name in MARKER_NAMES}
    counts = {name: 0 for name in MARKER_NAMES}
    blocks: dict[str, dict] = {}
    out_lines: list[str] = []

    active_name: str | None = None
    active_start = -1
    active_lines: list[str] = []

    for idx, line in enumerate(body.split("\n")):
        stripped = line.rstrip("\r")
        if stripped in begin_map:
            name = begin_map[stripped]
            if active_name is not None:
                raise ValueError(f"Nested marker: '{name}:begin' inside '{active_name}'")
            if counts[name] >= 1:
                raise ValueError(f"Duplicate marker block: '{name}'")
            counts[name] += 1
            active_name = name
            active_start = idx
            active_lines = []
            continue
        if stripped in end_map:
            name = end_map[stripped]
            if active_name != name:
                raise ValueError(f"Unmatched end marker: '{name}:end' (active: {active_name})")
            blocks[name] = {"start": active_start, "end": idx, "lines": active_lines}
            active_name = None
            active_start = -1
            active_lines = []
            continue
        if active_name is not None:
            active_lines.append(line)
        else:
            out_lines.append(line)

    if active_name is not None:
        raise ValueError(f"Unclosed marker block: '{active_name}'")

    if "pr-final-stage" in blocks:
        inner = blocks["pr-final-stage"]["lines"]
        if len(inner) != 1 or inner[0].rstrip("\r") not in ALLOWED_STAGE_LINES:
            raise ValueError(
                "pr-final-stage block must contain exactly one line: "
                "'Final status: WITHHELD' or 'Final status: FINAL_READY'"
            )

    if "pr-closing-review-gist" in blocks:
        inner = blocks["pr-closing-review-gist"]["lines"]
        if len(inner) != 1:
            raise ValueError("pr-closing-review-gist block must contain exactly one line")
        _validate_closing_gist_line(inner[0])

    return "\n".join(out_lines), counts, blocks


def compute_claim_sha256(body: str) -> tuple[str, dict[str, int], dict[str, dict]]:
    stripped, counts, blocks = parse_markers(body)
    return _sha256_text(stripped), counts, blocks


def _iter_active_lines(text: str) -> list[tuple[int, str]]:
    """Return (lineno, line) excluding HTML comments and fenced code blocks."""
    out: list[tuple[int, str]] = []
    in_comment = False
    fence_char: str | None = None
    for lineno, raw in enumerate(text.split("\n"), start=1):
        line = raw.rstrip("\r")
        stripped = line.lstrip()
        if fence_char is not None:
            if stripped.startswith(fence_char * 3):
                fence_char = None
            continue
        if not in_comment and (stripped.startswith("```") or stripped.startswith("~~~")):
            fence_char = stripped[0]
            continue
        if in_comment:
            end_pos = line.find("-->")
            if end_pos == -1:
                continue
            line = line[end_pos + 3 :]
            in_comment = False
        cleaned = re.sub(r"<!--.*?-->", "", line)
        start_pos = cleaned.find("<!--")
        if start_pos != -1:
            cleaned = cleaned[:start_pos]
            in_comment = True
        out.append((lineno, cleaned))
    return out


def _find_invalid_sha256(text: str, source: str) -> list[str]:
    errors: list[str] = []
    for lineno, line in enumerate(text.split("\n"), start=1):
        line_clean = line.rstrip("\r")
        for match in SHA256_FIELD_RE.finditer(line_clean):
            token = match.group(1)
            ellipsis = bool(match.group(2))
            if len(token) == 64 and not ellipsis:
                continue
            has_digit = bool(re.search(r"[0-9]", token))
            if (has_digit and len(token) != 64) or (ellipsis and len(token) >= 4):
                errors.append(
                    f"Invalid/truncated SHA-256 digest in {source}:{lineno} (len={len(token)})"
                )
    return errors


def validate_receipt(
    receipt_text: str,
    head: str,
    *,
    expected_sha256: str | None = None,
    expected_reviewer: str | None = None,
) -> list[str]:
    """Validate a closing reviewer receipt before preflight approval or publish."""
    errors: list[str] = []
    if len(receipt_text) > MAX_RECEIPT_CHARS:
        errors.append(f"Receipt length {len(receipt_text)} exceeds max {MAX_RECEIPT_CHARS} chars")
    for lineno, raw in enumerate(receipt_text.split("\n"), start=1):
        line = raw.rstrip("\r")
        if LOCAL_PATH_RE.search(line):
            errors.append(f"Receipt contains local absolute path at line {lineno}")
        for em in EMAIL_RE.finditer(line):
            if not RETINA_ASSET_RE.search(em.group(0)):
                errors.append(f"Receipt contains email address at line {lineno}")
    errors.extend(_find_invalid_sha256(receipt_text, "receipt"))
    non_empty = [ln.rstrip("\r").strip() for ln in receipt_text.split("\n") if ln.strip()]
    expected_last = f"FINAL APPROVAL at {head}"
    if not non_empty or non_empty[-1] != expected_last:
        errors.append(f"Receipt final non-empty line must equal '{expected_last}'")
    if expected_sha256 is not None:
        actual = _sha256_text(receipt_text)
        if actual != expected_sha256:
            errors.append(
                f"Receipt SHA-256 mismatch: actual={actual} expected={expected_sha256}"
            )
    if expected_reviewer is not None and expected_reviewer not in receipt_text:
        errors.append("Receipt missing expected reviewer attribution")
    return errors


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


def _is_not_found_error(exc: Exception) -> bool:
    if isinstance(exc, subprocess.CalledProcessError):
        stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
        stdout = (exc.stdout or b"").decode("utf-8", errors="replace")
        return "HTTP 404" in stderr or '"status":"404"' in stdout.replace(" ", "")
    return "404" in str(exc) and "Not Found" in str(exc)


def _fetch_required_contexts(repo: str, base_branch: str, gh_runner: GhRunner) -> tuple[list[str], dict]:
    encoded = urllib.parse.quote(base_branch, safe="")
    contexts: set[str] = set()
    status: dict[str, str] = {}

    try:
        raw = gh_runner(["api", f"repos/{repo}/branches/{encoded}/protection/required_status_checks"])
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict):
            contexts.update(str(c) for c in data.get("contexts") or [] if c)
            for chk in data.get("checks") or []:
                if isinstance(chk, dict) and chk.get("context"):
                    contexts.add(str(chk["context"]))
        status["classic_protection"] = "verified"
    except Exception as exc:
        if _is_not_found_error(exc):
            status["classic_protection"] = "not_protected_404"
        else:
            raise RuntimeError(
                f"Failed to query branch protection required checks for {repo}:{base_branch}: {exc}"
            ) from exc

    try:
        raw = gh_runner(["api", f"repos/{repo}/rules/branches/{encoded}"])
        rules = json.loads(raw.decode("utf-8"))
        if isinstance(rules, list):
            for rule in rules:
                if isinstance(rule, dict) and rule.get("type") == "required_status_checks":
                    for chk in (rule.get("parameters") or {}).get("required_status_checks") or []:
                        if isinstance(chk, dict) and chk.get("context"):
                            contexts.add(str(chk["context"]))
        status["rulesets"] = "verified"
    except Exception as exc:
        if _is_not_found_error(exc):
            status["rulesets"] = "none_404"
        else:
            raise RuntimeError(
                f"Failed to query ruleset required checks for {repo}:{base_branch}: {exc}"
            ) from exc

    return sorted(contexts), status


def _write_sha256sums(out_dir: Path) -> str:
    entries: list[str] = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(out_dir).as_posix()
        if rel == "SHA256SUMS":
            continue
        entries.append(f"{_sha256_bytes(path.read_bytes())}  {rel}")
    content = "\n".join(entries) + ("\n" if entries else "")
    (out_dir / "SHA256SUMS").write_bytes(content.encode("utf-8"))
    return _sha256_text(content)


def verify_packet_manifest(packet_dir: Path) -> list[str]:
    """Verify every file in a sealed packet against SHA256SUMS and pr.json."""
    errors: list[str] = []
    sums_path = packet_dir / "SHA256SUMS"
    if not sums_path.is_file():
        return ["Packet missing SHA256SUMS manifest"]
    recorded: dict[str, str] = {}
    for lineno, raw in enumerate(_read_utf8_exact(sums_path).split("\n"), start=1):
        line = raw.rstrip("\r")
        if not line:
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or not SHA64_RE.match(parts[0]):
            errors.append(f"Malformed SHA256SUMS line {lineno}")
            continue
        recorded[parts[1]] = parts[0]

    actual_files = {
        p.relative_to(packet_dir).as_posix()
        for p in packet_dir.rglob("*")
        if p.is_file() and p.relative_to(packet_dir).as_posix() != "SHA256SUMS"
    }
    for extra in sorted(actual_files - recorded.keys()):
        errors.append(f"Unmanifested file in packet: {extra}")
    for rel, digest in sorted(recorded.items()):
        target = packet_dir / rel
        if not target.is_file():
            errors.append(f"Missing manifested packet file: {rel}")
            continue
        actual_digest = _sha256_bytes(target.read_bytes())
        if actual_digest != digest:
            errors.append(f"Packet manifest hash mismatch for {rel}")

    pr_path = packet_dir / "pr.json"
    body_path = packet_dir / "body.md"
    diff_path = packet_dir / "full.diff"
    if pr_path.is_file() and body_path.is_file():
        meta = json.loads(_read_utf8_exact(pr_path))
        try:
            body_claim, _, _ = compute_claim_sha256(_read_utf8_exact(body_path))
            if body_claim != meta.get("claim_sha256"):
                errors.append("Packet body.md claim_sha256 does not match pr.json")
        except ValueError as exc:
            errors.append(f"Packet body.md marker error: {exc}")
        if diff_path.is_file() and _sha256_bytes(diff_path.read_bytes()) != meta.get("diff_sha256"):
            errors.append("Packet full.diff SHA-256 does not match pr.json")
    return errors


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
    """Build a sealed Stage 5 closing-review packet inside a fresh directory."""
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"Packet output directory must be fresh/empty: {out_dir}")

    pr_data = json.loads(gh_runner(["api", f"repos/{repo}/pulls/{pr_number}"]).decode("utf-8"))
    live_head = _validate_sha40(str(pr_data["head"]["sha"]), "live head")
    live_base = _validate_sha40(str(pr_data["base"]["sha"]), "live base")
    resolved_base_branch = base_branch or pr_data["base"].get("ref") or "main"
    if head is not None:
        _validate_sha40(head, "head")
        if head != live_head:
            raise ValueError(f"Requested head {head} != live PR head {live_head}")
    resolved_head = head or live_head
    resolved_base = _validate_sha40(base, "base") if base is not None else live_base

    # Validate extra files before writing anything.
    if extra_files:
        seen_names: set[str] = set()
        for src in extra_files:
            if src.name in RESERVED_PACKET_FILES or src.name in seen_names:
                raise ValueError(f"Refusing colliding extra file name: '{src.name}'")
            seen_names.add(src.name)

    body = pr_data.get("body") or ""
    claim_sha, marker_counts, _ = compute_claim_sha256(body)

    mb_raw = git_runner(git_dir, ["merge-base", resolved_base, resolved_head]).decode("utf-8").strip()
    diff_base = _validate_sha40(mb_raw, "merge-base")

    out_dir.mkdir(parents=True, exist_ok=True)
    raw_txt = git_runner(git_dir, ["diff", "--raw", "--no-abbrev", diff_base, resolved_head])
    full_diff = git_runner(git_dir, ["diff", "--full-index", "--binary", diff_base, resolved_head])
    plain_diff = git_runner(git_dir, ["diff", diff_base, resolved_head])
    prod_args = ["diff", "-W", "--full-index", diff_base, resolved_head]
    if prod_paths:
        prod_args.extend(["--", *prod_paths])
    prod_diff = git_runner(git_dir, prod_args)

    (out_dir / "raw.txt").write_bytes(raw_txt)
    (out_dir / "full.diff").write_bytes(full_diff)
    (out_dir / "prod-functions.diff").write_bytes(prod_diff)
    if spec_path and spec_path != "-":
        (out_dir / "spec.md").write_bytes(
            git_runner(git_dir, ["show", f"{resolved_head}:{spec_path}"])
        )
    if extra_files:
        extras_dir = out_dir / "extras"
        extras_dir.mkdir()
        for src in extra_files:
            shutil.copy2(src, extras_dir / src.name)

    (out_dir / "body.md").write_bytes(body.encode("utf-8"))

    checks_raw = gh_runner(
        ["api", "--paginate", "--slurp", f"repos/{repo}/commits/{resolved_head}/check-runs?per_page=100"]
    )
    tsv_lines: list[str] = []
    check_summary: dict[str, int] = {}
    for run in _flatten_pages(checks_raw, list_key="check_runs"):
        status = str(run.get("status") or "")
        conclusion = str(run.get("conclusion") or "")
        tsv_lines.append(
            "\t".join(
                str(run.get(k) or "")
                for k in ("name", "status", "conclusion", "completed_at", "html_url")
            )
        )
        key = f"{status}:{conclusion or 'none'}"
        check_summary[key] = check_summary.get(key, 0) + 1
    (out_dir / "check-runs.tsv").write_bytes(
        ("\n".join(tsv_lines) + ("\n" if tsv_lines else "")).encode("utf-8")
    )

    required_contexts, required_status = _fetch_required_contexts(
        repo, resolved_base_branch, gh_runner
    )
    (out_dir / "required-contexts.txt").write_bytes(
        ("\n".join(required_contexts) + ("\n" if required_contexts else "")).encode("utf-8")
    )

    render_payload = json.dumps({"text": body, "mode": "gfm", "context": repo}).encode("utf-8")
    rendered_html = gh_runner(["api", "markdown", "--input", "-"], input_bytes=render_payload)
    rendered_text = rendered_html.decode("utf-8", errors="replace")
    (out_dir / "rendered-check.json").write_bytes(
        (
            json.dumps(
                {
                    "status": "rendered_snapshot",
                    "context": repo,
                    "html_sha256": _sha256_bytes(rendered_html),
                    "html_length": len(rendered_text),
                    "img_count": len(re.findall(r"<img\b", rendered_text, re.IGNORECASE)),
                    "video_count": len(re.findall(r"<video\b", rendered_text, re.IGNORECASE)),
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
    )

    comments_raw = gh_runner(
        ["api", "--paginate", "--slurp", f"repos/{repo}/issues/{pr_number}/comments?per_page=100"]
    )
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
        for c in _flatten_pages(comments_raw)
    ]
    (out_dir / "comments.json").write_bytes(
        (json.dumps(comments_snapshot, indent=2) + "\n").encode("utf-8")
    )

    reviews_raw = gh_runner(
        ["api", "--paginate", "--slurp", f"repos/{repo}/pulls/{pr_number}/reviews?per_page=100"]
    )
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
        for r in _flatten_pages(reviews_raw)
    ]
    (out_dir / "reviews.json").write_bytes(
        (json.dumps(reviews_snapshot, indent=2) + "\n").encode("utf-8")
    )

    pr_meta = {
        "number": pr_data.get("number"),
        "state": pr_data.get("state"),
        "draft": pr_data.get("draft"),
        "mergeable": pr_data.get("mergeable"),
        "mergeable_state": pr_data.get("mergeable_state"),
        "title": pr_data.get("title"),
        "head": resolved_head,
        "base": resolved_base,
        "diff_base": diff_base,
        "base_ref": resolved_base_branch,
        "labels": [l.get("name") for l in pr_data.get("labels") or []],
        "claim_sha256": claim_sha,
        "diff_sha256": _sha256_bytes(full_diff),
        "diff_sha256_plain": _sha256_bytes(plain_diff),
        "body_length": len(body),
        "marker_counts": marker_counts,
        "check_summary": check_summary,
        "required_contexts_status": required_status,
    }
    (out_dir / "pr.json").write_bytes((json.dumps(pr_meta, indent=2) + "\n").encode("utf-8"))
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
    active = [line for _, line in _iter_active_lines(body)]
    joined = "\n".join(active)
    requires_visual = (
        "visual findings required" in joined.lower()
        and not VISUAL_NEGATED_RE.search(joined)
    )
    section_start: int | None = None
    for idx, line in enumerate(active):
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
    for line in active[section_start:]:
        if ANY_HEADING_RE.match(line.strip()):
            break
        section_lines.append(line)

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
                if re.search(r"\bhead\b|\breviewed\s+sha\b", h, re.IGNORECASE)
                and not re.search(r"\bbase\b", h, re.IGNORECASE)
            ]
            if not head_cols:
                errors.append(
                    "Visual findings table must include a 'Head' or 'Reviewed head' column"
                )
            i += 2
            while i < len(section_lines) and "|" in section_lines[i]:
                row_text = section_lines[i].strip()
                if not row_text:
                    break
                cells = _split_table_row(row_text)
                data_rows += 1
                for col in head_cols:
                    cell = cells[col] if col < len(cells) else ""
                    if cell.strip("` ").lower() != head.lower():
                        errors.append(
                            f"Visual findings row {data_rows} column '{headers[col]}' "
                            f"has '{cell}', expected exact head {head}"
                        )
                i += 1
        else:
            i += 1

    if data_rows == 0:
        errors.append("'### Reviewer visual findings' section has no markdown table data rows")
    return errors


def run_preflight(
    *,
    body: str,
    head: str,
    receipt: str | None = None,
    comments: list[dict] | None = None,
    packet_dir: Path | None = None,
) -> dict:
    """Run deterministic Stage 5 provenance checks before calling the cold reviewer."""
    checks: dict[str, list[str]] = {
        "packet_manifest": [],
        "evidence_marker": [],
        "marker_state": [],
        "visual_findings": [],
        "sha256_full": [],
        "receipt": [],
    }
    if packet_dir is not None:
        checks["packet_manifest"].extend(verify_packet_manifest(packet_dir))

    if not SHA40_RE.match(head):
        checks["evidence_marker"].append(f"Expected 40-char lowercase hex head SHA, got '{head}'")

    evidence_matches = 0
    for lineno, line in _iter_active_lines(body):
        m = EVIDENCE_LINE_RE.search(line)
        if not m:
            continue
        evidence_matches += 1
        vm = EVIDENCE_VALUE_RE.match(m.group(1).strip())
        if not vm:
            checks["evidence_marker"].append(f"Malformed **Evidence** marker at body:{lineno}")
            continue
        cited_sha = vm.group(3).lower()
        if cited_sha != head.lower():
            checks["evidence_marker"].append(
                f"**Evidence** marker at body:{lineno} cites head '{cited_sha}', expected '{head}'"
            )
    if evidence_matches == 0:
        checks["evidence_marker"].append(
            f"Missing '**Evidence**: <url> (head {head})' marker in PR body"
        )

    try:
        _, counts, blocks = parse_markers(body)
        if counts["pr-final-stage"] != 1:
            checks["marker_state"].append(
                f"Expected exactly 1 pr-final-stage block, found {counts['pr-final-stage']}"
            )
        else:
            stage_line = blocks["pr-final-stage"]["lines"][0].rstrip("\r")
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

    checks["visual_findings"].extend(_check_visual_findings(body, head))
    checks["sha256_full"].extend(_find_invalid_sha256(body, "body"))
    if comments:
        for comment in comments:
            checks["sha256_full"].extend(
                _find_invalid_sha256(comment.get("body") or "", f"comment:{comment.get('id', '?')}")
            )
    if receipt is not None:
        checks["receipt"].extend(validate_receipt(receipt, head))

    return {"passed": all(not errs for errs in checks.values()), "head": head, "checks": checks}


@contextlib.contextmanager
def _exclusive_lock(lock_path: Path | None):
    if lock_path is None:
        yield
        return
    if fcntl is None:
        raise RuntimeError("fcntl unavailable; cannot acquire exclusive lock file")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"Could not acquire exclusive lock: {lock_path}") from exc
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _line_eol(lines: list[str], idx: int, body: str) -> str:
    if lines[idx].endswith("\r"):
        return "\r\n"
    return "\r\n" if "\r\n" in body else "\n"


def publish_stamp(
    *,
    repo: str,
    pr_number: int,
    head: str,
    base: str,
    claim_sha: str,
    receipt_text: str,
    mode: str,
    exclusive_owner: bool = False,
    lock_path: Path | None = None,
    expected_receipt_sha256: str | None = None,
    expected_reviewer: str | None = None,
    sleep_seconds: float = 0.0,
    gh_runner: GhRunner = default_gh_runner,
) -> dict:
    """Guarded two-step publish for Stage 5 receipt and FINAL_READY transition.

    GitHub REST PATCH lacks atomic If-Match conditional writes, so callers MUST
    hold verified exclusive ownership of the PR body across read/write/readback.
    """
    if not exclusive_owner:
        raise RuntimeError(
            "Refusing unguarded REST PATCH: pass exclusive_owner=True / --exclusive-owner "
            "after confirming exclusive PR-body ownership"
        )
    if mode not in ("receipt", "final-ready"):
        raise ValueError(f"Unsupported mode: {mode}")
    _validate_sha40(head, "head")
    _validate_sha40(base, "base")
    _validate_sha64(claim_sha, "claim_sha256")
    if expected_receipt_sha256 is not None:
        _validate_sha64(expected_receipt_sha256, "expected_receipt_sha256")

    rec_errors = validate_receipt(
        receipt_text,
        head,
        expected_sha256=expected_receipt_sha256,
        expected_reviewer=expected_reviewer,
    )
    if rec_errors:
        raise RuntimeError("Invalid receipt: " + "; ".join(rec_errors))

    def _fetch_pr() -> dict:
        return json.loads(gh_runner(["api", f"repos/{repo}/pulls/{pr_number}"]).decode("utf-8"))

    def _assert_tuple(pr_obj: dict, label: str) -> tuple[str, dict[str, int], dict[str, dict]]:
        if pr_obj.get("state") != "open":
            raise RuntimeError(f"{label}: PR #{pr_number} is not open (state={pr_obj.get('state')})")
        if pr_obj["head"]["sha"] != head:
            raise RuntimeError(f"{label}: head mismatch live={pr_obj['head']['sha']} expected={head}")
        if pr_obj["base"]["sha"] != base:
            raise RuntimeError(f"{label}: base mismatch live={pr_obj['base']['sha']} expected={base}")
        c_sha, counts, blocks = compute_claim_sha256(pr_obj.get("body") or "")
        if c_sha != claim_sha:
            raise RuntimeError(f"{label}: claim_sha256 mismatch live={c_sha} expected={claim_sha}")
        if counts["pr-final-stage"] != 1:
            raise RuntimeError(
                f"{label}: expected 1 pr-final-stage block, found {counts['pr-final-stage']}"
            )
        return c_sha, counts, blocks

    def _patch_body(new_body_str: str) -> None:
        payload = json.dumps({"body": new_body_str}).encode("utf-8")
        gh_runner(
            ["api", "-X", "PATCH", f"repos/{repo}/pulls/{pr_number}", "--input", "-"],
            input_bytes=payload,
        )

    def _replace_stage_line(lines: list[str], stage_block: dict, eol: str, new_status: str) -> str:
        updated = list(lines)
        cr = "\r" if eol == "\r\n" else ""
        updated[stage_block["start"] + 1] = f"Final status: {new_status}{cr}"
        return "\n".join(updated)

    with _exclusive_lock(lock_path):
        pr = _fetch_pr()
        body = pr.get("body") or ""
        initial_updated_at = pr.get("updated_at")
        _, counts, blocks = _assert_tuple(pr, "pre-build")
        lines = body.split("\n")
        stage_blk = blocks["pr-final-stage"]
        eol = _line_eol(lines, stage_blk["start"], body)
        cr = "\r" if eol == "\r\n" else ""
        receipt_lines = receipt_text.split("\n")
        stamp_lines = [
            f"<!-- pr-final-stamp:begin -->{cr}",
            *receipt_lines,
            f"<!-- pr-final-stamp:end -->{cr if lines[stage_blk['end']].endswith(chr(13)) else ''}",
        ]

        if mode == "receipt":
            if counts["pr-final-stamp"] != 0:
                raise RuntimeError(
                    f"Expected 0 pr-final-stamp blocks in receipt mode, found {counts['pr-final-stamp']}"
                )
            if stage_blk["lines"][0].rstrip("\r") != "Final status: WITHHELD":
                raise RuntimeError("Expected 'Final status: WITHHELD' before receipt publication")
            if not lines[stage_blk["end"]].endswith("\r") and cr == "\r":
                lines[stage_blk["end"]] += "\r"
            end_idx = stage_blk["end"]
            new_body = "\n".join([*lines[: end_idx + 1], *stamp_lines, *lines[end_idx + 1 :]])
        else:
            if counts["pr-final-stamp"] != 1:
                raise RuntimeError("Attempt identity failed: expected 1 pr-final-stamp block")
            existing_payload = "\n".join(blocks["pr-final-stamp"]["lines"])
            if existing_payload != receipt_text:
                raise RuntimeError(
                    "Attempt identity failed: live pr-final-stamp payload does not match receipt byte-for-byte"
                )
            if stage_blk["lines"][0].rstrip("\r") != "Final status: WITHHELD":
                raise RuntimeError("Expected 'Final status: WITHHELD' before FINAL_READY promotion")
            new_body = _replace_stage_line(lines, stage_blk, eol, "FINAL_READY")

        if len(new_body) >= MAX_PR_BODY_LEN:
            raise RuntimeError(
                f"Updated PR body length {len(new_body)} exceeds GitHub limit {MAX_PR_BODY_LEN}"
            )
        new_claim, _, _ = compute_claim_sha256(new_body)
        if new_claim != claim_sha:
            raise RuntimeError(f"Updated claim_sha256 drifted: {new_claim} != {claim_sha}")

        latest = _fetch_pr()
        if (
            latest.get("body") != body
            or latest.get("updated_at") != initial_updated_at
            or latest["head"]["sha"] != head
            or latest["base"]["sha"] != base
            or latest.get("state") != "open"
        ):
            raise RuntimeError("PR moved before PATCH; aborting without write")

        _patch_body(new_body)
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)
        after = _fetch_pr()
        try:
            readback_claim, after_counts, after_blocks = _assert_tuple(after, "readback")
            if after.get("body") != new_body:
                raise RuntimeError("Post-PATCH readback body mismatch")
        except RuntimeError as exc:
            # Attempt guarded withdrawal only if promoting FINAL_READY and our attempt still owns the body.
            if mode == "final-ready":
                try:
                    a_body = after.get("body") or ""
                    _, a_counts, a_blocks = parse_markers(a_body)
                    if (
                        after.get("state") == "open"
                        and after["head"]["sha"] == head
                        and after["base"]["sha"] == base
                        and a_counts["pr-final-stamp"] == 1
                        and a_counts["pr-final-stage"] == 1
                        and "\n".join(a_blocks["pr-final-stamp"]["lines"]) == receipt_text
                        and a_blocks["pr-final-stage"]["lines"][0].rstrip("\r") == "Final status: FINAL_READY"
                    ):
                        a_lines = a_body.split("\n")
                        a_eol = _line_eol(a_lines, a_blocks["pr-final-stage"]["start"], a_body)
                        _patch_body(
                            _replace_stage_line(a_lines, a_blocks["pr-final-stage"], a_eol, "WITHHELD")
                        )
                except Exception:
                    raise RuntimeError(
                        f"{exc}; UNCERTAIN PUBLIC READINESS — withdrawal unverified"
                    ) from exc
            raise

    return {
        "mode": mode,
        "head": head,
        "base": base,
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

    pre_p = sub.add_parser("preflight", help="Run deterministic provenance checks before cold review")
    src = pre_p.add_mutually_exclusive_group(required=True)
    src.add_argument("--body", type=Path)
    src.add_argument("--packet", type=Path)
    pre_p.add_argument("--head")
    pre_p.add_argument("--receipt", type=Path)
    pre_p.add_argument("--comments", type=Path)
    pre_p.add_argument("--json", action="store_true")

    pub_p = sub.add_parser("publish", help="Guarded two-step publish (receipt -> final-ready)")
    pub_p.add_argument("--repo", required=True)
    pub_p.add_argument("--pr", required=True, type=int)
    pub_p.add_argument("--head", required=True)
    pub_p.add_argument("--base", required=True)
    pub_p.add_argument("--claim-sha", required=True)
    pub_p.add_argument("--receipt", required=True, type=Path)
    pub_p.add_argument("--receipt-sha256")
    pub_p.add_argument("--reviewer")
    pub_p.add_argument("--mode", required=True, choices=("receipt", "final-ready"))
    pub_p.add_argument("--exclusive-owner", action="store_true")
    pub_p.add_argument("--lock-file", type=Path)
    pub_p.add_argument("--sleep-seconds", type=float, default=0.0)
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
            for k in (
                "claim_sha256",
                "diff_sha256",
                "diff_sha256_plain",
                "head",
                "base",
                "diff_base",
                "mergeable_state",
                "body_length",
                "sha256sums_digest",
            ):
                print(f"{k} {meta[k]}")
            for key, count in sorted(meta["check_summary"].items()):
                print(f"checks {key} {count}")
        return 0

    if args.command == "preflight":
        comments_data: list[dict] | None = None
        packet_dir: Path | None = None
        if args.packet:
            packet_dir = args.packet
            body_text = _read_utf8_exact(packet_dir / "body.md")
            pr_meta = json.loads(_read_utf8_exact(packet_dir / "pr.json"))
            head = args.head or pr_meta["head"]
            comments_path = args.comments or (packet_dir / "comments.json")
            if comments_path.is_file():
                comments_data = json.loads(_read_utf8_exact(comments_path))
        else:
            if not args.head:
                parser.error("--head is required when using --body")
            body_text = _read_utf8_exact(args.body)
            head = args.head
            if args.comments and args.comments.is_file():
                comments_data = json.loads(_read_utf8_exact(args.comments))

        receipt_text = _read_utf8_exact(args.receipt) if args.receipt else None
        result = run_preflight(
            body=body_text,
            head=head,
            receipt=receipt_text,
            comments=comments_data,
            packet_dir=packet_dir,
        )
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            for name, errs in result["checks"].items():
                print(f"{'PASS' if not errs else 'FAIL'} {name}")
                for err in errs:
                    print(f"  - {err}")
        return 0 if result["passed"] else 1

    if args.command == "publish":
        result = publish_stamp(
            repo=args.repo,
            pr_number=args.pr,
            head=args.head,
            base=args.base,
            claim_sha=args.claim_sha,
            receipt_text=_read_utf8_exact(args.receipt),
            mode=args.mode,
            exclusive_owner=args.exclusive_owner,
            lock_path=args.lock_file,
            expected_receipt_sha256=args.receipt_sha256,
            expected_reviewer=args.reviewer,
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
