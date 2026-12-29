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
MAX_RECEIPT_CHARS = 2300  # Compact closing-stamp receipt ceiling per workflow caller contract.
DEFAULT_TIMEOUT = 60

MANDATORY_PACKET_FILES = frozenset(
    {
        "pr.json",
        "body.md",
        "raw.txt",
        "full.diff",
        "prod-functions.diff",
        "check-runs.tsv",
        "required-contexts.txt",
        "rendered-check.json",
        "comments.json",
        "reviews.json",
    }
)
RESERVED_PACKET_FILES = MANDATORY_PACKET_FILES | frozenset({"spec.md", "SHA256SUMS"})

SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
EVIDENCE_LINE_RE = re.compile(r"\*\*Evidence\*\*:\s*(.*)")
EVIDENCE_VALUE_RE = re.compile(
    r"^(?:\[[^\]]+\]\((https?://[^)\s]+)\)|(https?://\S+))\s*\(head\s+([0-9a-fA-F]{7,40})\)\.?(?:\s|$)"
)
SHA256_FIELD_RE = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:[A-Za-z0-9_]*sha[-_]?256)\b[`\"'*|\s:=]+[`\"'*|]*"
    r"([0-9a-fA-F]{3,})[`\"']?(\.\.\.|…)?(?![0-9a-fA-F])",
    re.IGNORECASE,
)
LOCAL_PATH_RE = re.compile(
    r"(?:^|[\s(`'\"\[<=:,]|file://)(/(?:Users|home|Volumes|tmp|private/(?:tmp|var)|var/folders)/)",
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
GIST_URL_RE = re.compile(r"^https://gist\.github\.com/[A-Za-z0-9_.-]+/[0-9a-fA-F]+$")
HEX40_EXACT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
HEX64_EXACT_RE = re.compile(r"^[0-9a-fA-F]{64}$")
FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})")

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


def _validate_closing_gist_line(
    line: str,
    *,
    expected_head: str | None = None,
    expected_receipt_sha256: str | None = None,
    expected_reviewer: str | None = None,
) -> None:
    text = line.rstrip("\r").strip()
    tokens = text.split()
    if len(tokens) != 6:
        raise ValueError(
            "pr-closing-review-gist must contain exactly 6 fields: "
            "URL, gist revision, head SHA, original SHA-256, sanitized SHA-256, and attribution"
        )
    gist_url, gist_rev, reviewed_head, orig_sha, san_sha, attribution = tokens
    if not GIST_URL_RE.match(gist_url):
        raise ValueError("pr-closing-review-gist field 1 must be a full gist URL")
    if not HEX40_EXACT_RE.match(gist_rev):
        raise ValueError("pr-closing-review-gist field 2 must be a 40-hex gist revision")
    if not HEX40_EXACT_RE.match(reviewed_head):
        raise ValueError("pr-closing-review-gist field 3 must be a 40-hex reviewed head SHA")
    if expected_head is not None and reviewed_head.lower() != expected_head.lower():
        raise ValueError("pr-closing-review-gist reviewed head does not match expected head")
    if not HEX64_EXACT_RE.match(orig_sha):
        raise ValueError("pr-closing-review-gist field 4 must be a 64-hex original receipt SHA-256")
    if expected_receipt_sha256 is not None and orig_sha.lower() != expected_receipt_sha256.lower():
        raise ValueError("pr-closing-review-gist original SHA-256 does not match expected receipt")
    if not HEX64_EXACT_RE.match(san_sha):
        raise ValueError("pr-closing-review-gist field 5 must be a 64-hex sanitized text SHA-256")
    if not attribution:
        raise ValueError("pr-closing-review-gist field 6 must be non-empty reviewer attribution")
    if expected_reviewer is not None and attribution != expected_reviewer.strip():
        raise ValueError("pr-closing-review-gist attribution does not match expected reviewer")


def parse_markers(
    body: str,
    *,
    expected_head: str | None = None,
    expected_receipt_sha256: str | None = None,
    expected_reviewer: str | None = None,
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
        _validate_closing_gist_line(
            inner[0],
            expected_head=expected_head,
            expected_receipt_sha256=expected_receipt_sha256,
            expected_reviewer=expected_reviewer,
        )

    return "\n".join(out_lines), counts, blocks


def compute_claim_sha256(
    body: str,
    *,
    expected_head: str | None = None,
    expected_receipt_sha256: str | None = None,
    expected_reviewer: str | None = None,
) -> tuple[str, dict[str, int], dict[str, dict]]:
    stripped, counts, blocks = parse_markers(
        body,
        expected_head=expected_head,
        expected_receipt_sha256=expected_receipt_sha256,
        expected_reviewer=expected_reviewer,
    )
    return _sha256_text(stripped), counts, blocks


def _iter_active_lines(text: str) -> list[tuple[int, str]]:
    """Return (lineno, line) excluding HTML comments and fenced code blocks."""
    out: list[tuple[int, str]] = []
    in_comment = False
    fence_char: str | None = None
    fence_len = 0
    for lineno, raw in enumerate(text.split("\n"), start=1):
        line = raw.rstrip("\r")
        stripped = line.lstrip()
        if fence_char is not None:
            m_close = FENCE_OPEN_RE.match(stripped)
            if (
                m_close
                and m_close.group(1)[0] == fence_char
                and len(m_close.group(1)) >= fence_len
                and not stripped[len(m_close.group(1)) :].strip()
            ):
                fence_char = None
                fence_len = 0
            continue
        if not in_comment:
            m_open = FENCE_OPEN_RE.match(stripped)
            if m_open:
                fence_char = m_open.group(1)[0]
                fence_len = len(m_open.group(1))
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
    non_empty = [ln.rstrip("\r") for ln in receipt_text.split("\n") if ln.rstrip("\r")]
    expected_last = f"FINAL APPROVAL at {head}"
    if not non_empty or non_empty[-1] != expected_last:
        errors.append(f"Receipt final non-empty line must equal '{expected_last}'")
    if expected_sha256 is not None:
        actual = _sha256_text(receipt_text)
        if actual != expected_sha256:
            errors.append(
                f"Receipt SHA-256 mismatch: actual={actual} expected={expected_sha256}"
            )
    if expected_reviewer is not None:
        reviewer = expected_reviewer.strip()
        if not reviewer:
            errors.append("Expected reviewer attribution must be non-empty")
        else:
            attr_lines = [
                m.group(1)
                for raw in receipt_text.split("\n")
                if (m := re.match(r"^(?:Reviewer|Attribution):\s*(.+?)\s*$", raw.rstrip("\r")))
            ]
            if len(attr_lines) != 1 or attr_lines[0] != reviewer:
                errors.append(
                    "Receipt must contain exactly one matching Reviewer/Attribution line"
                )
    return errors


def _parse_strict_pages(
    raw_json: bytes,
    list_key: str | None = None,
    *,
    require_total_count: bool = False,
) -> list[dict]:
    """Decode `--paginate --slurp` JSON strictly, rejecting malformed or incomplete pages."""
    pages = json.loads(raw_json.decode("utf-8"))
    if not isinstance(pages, list):
        raise RuntimeError(f"Malformed paginated API response: expected list, got {type(pages).__name__}")
    if require_total_count and not pages:
        raise RuntimeError("Malformed paginated API response: expected at least one page")
    out: list[dict] = []
    totals: list[int] = []
    for page in pages:
        if list_key is not None:
            if not isinstance(page, dict) or not isinstance(page.get(list_key), list):
                raise RuntimeError(f"Malformed paginated page: expected object with list '{list_key}'")
            if require_total_count:
                tc = page.get("total_count")
                if isinstance(tc, bool) or not isinstance(tc, int) or tc < 0:
                    raise RuntimeError("Malformed paginated page: missing or invalid 'total_count'")
                totals.append(tc)
            items = page[list_key]
        else:
            if not isinstance(page, list):
                raise RuntimeError("Malformed paginated page: expected list")
            items = page
        for entry in items:
            if not isinstance(entry, dict):
                raise RuntimeError("Malformed paginated entry: expected object")
            out.append(entry)
    if require_total_count:
        if len(set(totals)) != 1:
            raise RuntimeError(f"Inconsistent 'total_count' across pages: {totals}")
        if len(out) < totals[0]:
            raise RuntimeError(f"Incomplete paginated response: got {len(out)} of {totals[0]}")
    return out


def _assert_unique_check_run_ids(runs: list[dict], label: str) -> dict[int, dict]:
    """Validate every check-run has a unique non-bool integer ID and return ID -> run map."""
    by_id: dict[int, dict] = {}
    for run in runs:
        rid = run.get("id")
        if isinstance(rid, bool) or not isinstance(rid, int):
            raise RuntimeError(f"{label}: missing or invalid check-run ID in paginated response")
        if rid in by_id:
            raise RuntimeError(f"{label}: duplicate check-run ID {rid} in paginated response")
        by_id[rid] = run
    return by_id


def _is_not_found_error(exc: Exception) -> bool:
    if isinstance(exc, subprocess.CalledProcessError):
        stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
        stdout = (exc.stdout or b"").decode("utf-8", errors="replace")
        return "HTTP 404" in stderr or '"status":"404"' in stdout.replace(" ", "")
    return "404" in str(exc) and "Not Found" in str(exc)


def _fetch_required_checks(
    repo: str, base_branch: str, gh_runner: GhRunner
) -> tuple[list[tuple[str, int | None]], dict]:
    encoded = urllib.parse.quote(base_branch, safe="")
    required: set[tuple[str, int | None]] = set()
    status: dict[str, str] = {}

    try:
        raw = gh_runner(["api", f"repos/{repo}/branches/{encoded}/protection/required_status_checks"])
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected object from branch protection API, got {type(data).__name__}")
        raw_contexts = data.get("contexts")
        if raw_contexts is not None and (
            not isinstance(raw_contexts, list)
            or not all(isinstance(c, str) for c in raw_contexts)
        ):
            raise ValueError("Expected branch protection 'contexts' to be a list of strings")
        check_names_with_app: set[str] = set()
        raw_checks = data.get("checks")
        if raw_checks is not None and not isinstance(raw_checks, list):
            raise ValueError("Expected branch protection 'checks' to be a list")
        for chk in raw_checks or []:
            if not isinstance(chk, dict) or not isinstance(chk.get("context"), str) or not chk["context"].strip():
                raise ValueError("Expected branch protection check entry with non-empty string 'context'")
            app_id = chk.get("app_id")
            if app_id is not None and (isinstance(app_id, bool) or not isinstance(app_id, int)):
                raise ValueError("Expected integer 'app_id' in branch protection check entry")
            # GitHub classic branch protection uses -1 to mean "any GitHub App".
            normalized_app = None if app_id == -1 else app_id
            required.add((chk["context"], normalized_app))
            check_names_with_app.add(chk["context"])
        for ctx in raw_contexts or []:
            if ctx.strip() and ctx not in check_names_with_app:
                required.add((ctx, None))
        status["classic_protection"] = "verified"
    except Exception as exc:
        if _is_not_found_error(exc):
            status["classic_protection"] = "not_protected_404"
        else:
            raise RuntimeError(
                f"Failed to query branch protection required checks for {repo}:{base_branch}: {exc}"
            ) from exc

    try:
        raw = gh_runner(
            ["api", "--paginate", "--slurp", f"repos/{repo}/rules/branches/{encoded}?per_page=100"]
        )
        for rule in _parse_strict_pages(raw):
            if rule.get("type") == "required_status_checks":
                params = rule.get("parameters")
                if not isinstance(params, dict) or not isinstance(params.get("required_status_checks"), list):
                    raise ValueError(
                        "Expected ruleset 'parameters.required_status_checks' to be a list"
                    )
                req_checks = params["required_status_checks"]
                for chk in req_checks:
                    if not isinstance(chk, dict) or not isinstance(chk.get("context"), str) or not chk["context"].strip():
                        raise ValueError("Expected ruleset check entry with non-empty string 'context'")
                    int_id = chk.get("integration_id")
                    if int_id is not None and (isinstance(int_id, bool) or not isinstance(int_id, int)):
                        raise ValueError("Expected integer 'integration_id' in ruleset check entry")
                    required.add((chk["context"], int_id))
        status["rulesets"] = "verified"
    except Exception as exc:
        if _is_not_found_error(exc):
            status["rulesets"] = "none_404"
        else:
            raise RuntimeError(
                f"Failed to query ruleset required checks for {repo}:{base_branch}: {exc}"
            ) from exc

    return sorted(required, key=lambda item: (item[0], -1 if item[1] is None else item[1])), status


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
    """Verify mandatory files, safe paths, SHA256SUMS, and pr.json bindings."""
    errors: list[str] = []
    root = packet_dir.resolve()
    sums_path = packet_dir / "SHA256SUMS"
    if sums_path.is_symlink():
        return ["Packet SHA256SUMS manifest must not be a symlink"]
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
        digest, rel = parts
        if rel.startswith("/") or ".." in Path(rel).parts:
            errors.append(f"Unsafe path in SHA256SUMS line {lineno}: {rel}")
            continue
        if rel in recorded:
            errors.append(f"Duplicate entry in SHA256SUMS: {rel}")
            continue
        recorded[rel] = digest

    for required in sorted(MANDATORY_PACKET_FILES):
        if required not in recorded:
            errors.append(f"Mandatory packet file missing from SHA256SUMS: {required}")

    actual_files: set[str] = set()
    for p in packet_dir.rglob("*"):
        rel = p.relative_to(packet_dir).as_posix()
        if rel == "SHA256SUMS":
            continue
        if p.is_symlink():
            errors.append(f"Symlink not allowed in sealed packet: {rel}")
            continue
        if p.is_file():
            actual_files.add(rel)
    for extra in sorted(actual_files - recorded.keys()):
        errors.append(f"Unmanifested file in packet: {extra}")
    for rel, digest in sorted(recorded.items()):
        target = packet_dir / rel
        if target.is_symlink() or not target.is_file():
            errors.append(f"Missing or symlinked manifested packet file: {rel}")
            continue
        try:
            target.resolve().relative_to(root)
        except ValueError:
            errors.append(f"Packet manifest path escapes packet directory: {rel}")
            continue
        if _sha256_bytes(target.read_bytes()) != digest:
            errors.append(f"Packet manifest hash mismatch for {rel}")

    pr_path = packet_dir / "pr.json"
    body_path = packet_dir / "body.md"
    diff_path = packet_dir / "full.diff"
    if pr_path.is_file():
        try:
            meta = json.loads(_read_utf8_exact(pr_path))
        except json.JSONDecodeError as exc:
            errors.append(f"Corrupt packet pr.json: {exc}")
            return errors
        if not isinstance(meta, dict):
            errors.append("Packet pr.json must be a JSON object")
            return errors
        meta_head = meta.get("head")
        if not isinstance(meta_head, str) or not SHA40_RE.match(meta_head):
            errors.append("Packet pr.json missing valid 40-char head SHA")
        if body_path.is_file():
            try:
                body_claim, _, _ = compute_claim_sha256(
                    _read_utf8_exact(body_path), expected_head=meta_head if isinstance(meta_head, str) else None
                )
                if body_claim != meta.get("claim_sha256"):
                    errors.append("Packet body.md claim_sha256 does not match pr.json")
            except ValueError as exc:
                errors.append(f"Packet body.md marker error: {exc}")
        if not diff_path.is_file():
            errors.append("Packet missing mandatory full.diff")
        elif _sha256_bytes(diff_path.read_bytes()) != meta.get("diff_sha256"):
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
            if not src.is_file():
                raise ValueError(f"Extra file does not exist or is not a file: '{src}'")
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
    check_runs = _parse_strict_pages(checks_raw, list_key="check_runs", require_total_count=True)
    _assert_unique_check_run_ids(check_runs, "pack")
    for run in check_runs:
        status = str(run.get("status") or "")
        conclusion = str(run.get("conclusion") or "")
        app_id = (run.get("app") or {}).get("id") if isinstance(run.get("app"), dict) else ""
        tsv_lines.append(
            "\t".join(
                [
                    *(str(run.get(k) or "") for k in ("name", "status", "conclusion", "completed_at", "html_url")),
                    str(run.get("id") or ""),
                    str(app_id if app_id is not None else ""),
                ]
            )
        )
        key = f"{status}:{conclusion or 'none'}"
        check_summary[key] = check_summary.get(key, 0) + 1
    (out_dir / "check-runs.tsv").write_bytes(
        ("\n".join(tsv_lines) + ("\n" if tsv_lines else "")).encode("utf-8")
    )

    required_checks, required_status = _fetch_required_checks(
        repo, resolved_base_branch, gh_runner
    )
    required_contexts = sorted({ctx for ctx, _ in required_checks})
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
        for c in _parse_strict_pages(comments_raw)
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
        for r in _parse_strict_pages(reviews_raw)
    ]
    (out_dir / "reviews.json").write_bytes(
        (json.dumps(reviews_snapshot, indent=2) + "\n").encode("utf-8")
    )

    pr_meta = {
        "repo": repo,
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
        "required_checks": [{"context": ctx, "app_id": aid} for ctx, aid in required_checks],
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
    requires_visual = any(
        "visual findings required" in line.lower() and not VISUAL_NEGATED_RE.search(line)
        for line in active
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
        _, counts, blocks = parse_markers(body, expected_head=head)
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
    expected_receipt_sha256: str,
    expected_reviewer: str,
    expected_check_ids: list[int] | None = None,
    expected_required_checks: list[tuple[str, int | None]] | None = None,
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
    if not isinstance(expected_receipt_sha256, str) or not SHA64_RE.match(expected_receipt_sha256):
        raise ValueError("expected_receipt_sha256 must be a valid 64-char lowercase hex SHA-256")
    if not isinstance(expected_reviewer, str) or not expected_reviewer.strip():
        raise ValueError("expected_reviewer must be a non-empty reviewer identity")
    reviewer_id = expected_reviewer.strip()

    rec_errors = validate_receipt(
        receipt_text,
        head,
        expected_sha256=expected_receipt_sha256,
        expected_reviewer=reviewer_id,
    )
    if rec_errors:
        raise RuntimeError("Invalid receipt: " + "; ".join(rec_errors))

    def _fetch_pr() -> dict:
        return json.loads(gh_runner(["api", f"repos/{repo}/pulls/{pr_number}"]).decode("utf-8"))

    if mode == "final-ready" and expected_required_checks is None:
        raise ValueError(
            "expected_required_checks (from sealed packet --packet) is required for mode='final-ready'"
        )
    expected_req_checks: list[tuple[str, int | None]] | None = None
    if expected_required_checks is not None:
        validated_req: list[tuple[str, int | None]] = []
        for entry in expected_required_checks:
            if not isinstance(entry, tuple) or len(entry) != 2:
                raise ValueError("expected_required_checks entries must be (context, app_id) pairs")
            ctx, aid = entry
            if not isinstance(ctx, str) or not ctx.strip():
                raise ValueError("expected_required_checks context must be a non-empty string")
            if aid is not None and (isinstance(aid, bool) or not isinstance(aid, int)):
                raise ValueError("expected_required_checks app_id must be int or None (not bool)")
            validated_req.append((ctx, aid))
        expected_req_checks = sorted(
            validated_req, key=lambda item: (item[0], -1 if item[1] is None else item[1])
        )

    def _verify_readiness(pr_obj: dict, label: str) -> list[tuple[str, int | None]]:
        if pr_obj.get("draft") is not False:
            raise RuntimeError(f"{label}: PR #{pr_number} is still draft")
        if pr_obj.get("mergeable") is not True:
            raise RuntimeError(f"{label}: PR #{pr_number} mergeable={pr_obj.get('mergeable')}")
        if pr_obj.get("mergeable_state") != "clean":
            raise RuntimeError(
                f"{label}: PR #{pr_number} mergeable_state={pr_obj.get('mergeable_state')}"
            )
        base_ref = (pr_obj.get("base") or {}).get("ref") or "main"
        req_checks, _ = _fetch_required_checks(repo, base_ref, gh_runner)
        if expected_req_checks is not None and req_checks != expected_req_checks:
            raise RuntimeError(
                f"{label}: required checks drifted live={req_checks} expected={expected_req_checks}"
            )
        checks_raw = gh_runner(
            ["api", "--paginate", "--slurp", f"repos/{repo}/commits/{head}/check-runs?per_page=100"]
        )
        runs = _parse_strict_pages(checks_raw, list_key="check_runs", require_total_count=True)
        by_id = _assert_unique_check_run_ids(runs, label)

        raw_check_ids = list(expected_check_ids or [])
        if any(isinstance(i, bool) or not isinstance(i, int) or i <= 0 for i in raw_check_ids):
            raise ValueError("expected_check_ids must contain positive integers")
        pinned_ids = set(raw_check_ids)

        # Validate complete legacy commit statuses (paginated; fail closed on 404/null/truncated).
        status_by_ctx: dict[str, list[str]] = {}
        try:
            st_raw = gh_runner(
                ["api", "--paginate", "--slurp", f"repos/{repo}/commits/{head}/status?per_page=100"]
            )
            st_entries = _parse_strict_pages(st_raw, list_key="statuses", require_total_count=True)
            seen_st_ids: set[int] = set()
            for entry in st_entries:
                sid = entry.get("id")
                if sid is not None:
                    if isinstance(sid, bool) or not isinstance(sid, int):
                        raise ValueError("Invalid 'id' in commit status entry")
                    if sid in seen_st_ids:
                        raise ValueError(f"Duplicate commit status id {sid} in paginated response")
                    seen_st_ids.add(sid)
                ctx_name = entry.get("context")
                if not isinstance(ctx_name, str) or not ctx_name.strip():
                    raise ValueError("Expected commit status entry with non-empty string 'context'")
                status_by_ctx.setdefault(ctx_name, []).append(str(entry.get("state") or ""))
        except Exception as exc:
            raise RuntimeError(f"{label}: failed to query complete commit statuses: {exc}") from exc

        def _app_matches(run: dict, required_app_id: int | None) -> bool:
            if required_app_id is None:
                return True
            app = run.get("app")
            aid = app.get("id") if isinstance(app, dict) else None
            return not isinstance(aid, bool) and isinstance(aid, int) and aid == required_app_id

        def _is_pinned(run: dict) -> bool:
            rid = run.get("id")
            return not isinstance(rid, bool) and isinstance(rid, int) and rid in pinned_ids

        if req_checks:
            for ctx, required_app_id in req_checks:
                # For unbound required contexts, any non-success legacy status blocks promotion.
                legacy_states = status_by_ctx.get(ctx, [])
                if required_app_id is None and legacy_states and not all(s == "success" for s in legacy_states):
                    raise RuntimeError(
                        f"{label}: required legacy status '{ctx}' not all success: {legacy_states}"
                    )
                matching = [
                    r for r in runs if r.get("name") == ctx and _app_matches(r, required_app_id)
                ]
                if not matching:
                    if required_app_id is None and not pinned_ids and legacy_states and all(s == "success" for s in legacy_states):
                        continue
                    raise RuntimeError(
                        f"{label}: missing required check-run '{ctx}' (app_id={required_app_id})"
                    )
                if not all(
                    r.get("status") == "completed" and r.get("conclusion") == "success"
                    for r in matching
                ):
                    states = [(r.get("status"), r.get("conclusion")) for r in matching]
                    raise RuntimeError(
                        f"{label}: required check-run '{ctx}' (app_id={required_app_id}) "
                        f"not completed success: {states}"
                    )
                if not pinned_ids or not any(_is_pinned(r) for r in matching):
                    raise RuntimeError(
                        f"{label}: required check-run '{ctx}' does not match any pinned check-run id"
                    )
        elif not pinned_ids:
            raise RuntimeError(
                f"{label}: no required checks configured; pass --expected-check-id for every gating check-run"
            )

        for cid in sorted(pinned_ids):
            run = by_id.get(cid)
            if run is None:
                raise RuntimeError(f"{label}: pinned check-run id {cid} not found")
            if run.get("status") != "completed" or run.get("conclusion") != "success":
                raise RuntimeError(
                    f"{label}: pinned check-run id {cid} not completed success: "
                    f"({run.get('status')}, {run.get('conclusion')})"
                )
        return req_checks

    actual_receipt_sha256 = _sha256_text(receipt_text)
    def _assert_tuple(pr_obj: dict, label: str, *, check_readiness: bool = False) -> tuple[str, dict[str, int], dict[str, dict]]:
        nonlocal expected_req_checks
        if pr_obj.get("state") != "open":
            raise RuntimeError(f"{label}: PR #{pr_number} is not open (state={pr_obj.get('state')})")
        if pr_obj["head"]["sha"] != head:
            raise RuntimeError(f"{label}: head mismatch live={pr_obj['head']['sha']} expected={head}")
        if pr_obj["base"]["sha"] != base:
            raise RuntimeError(f"{label}: base mismatch live={pr_obj['base']['sha']} expected={base}")
        if check_readiness:
            observed_req = _verify_readiness(pr_obj, label)
            if expected_req_checks is None:
                expected_req_checks = observed_req
        c_sha, counts, blocks = compute_claim_sha256(
            pr_obj.get("body") or "",
            expected_head=head,
            expected_receipt_sha256=actual_receipt_sha256,
            expected_reviewer=reviewer_id,
        )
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
        _, counts, blocks = _assert_tuple(pr, "pre-build", check_readiness=(mode == "final-ready"))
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
        new_claim, _, _ = compute_claim_sha256(
            new_body,
            expected_head=head,
            expected_receipt_sha256=actual_receipt_sha256,
            expected_reviewer=reviewer_id,
        )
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
        if mode == "final-ready":
            _verify_readiness(latest, "pre-patch")

        after: dict | None = None
        try:
            _patch_body(new_body)
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)
            after = _fetch_pr()
            if not after.get("updated_at"):
                raise RuntimeError("readback missing updated_at")
            readback_claim, _, _ = _assert_tuple(after, "readback", check_readiness=(mode == "final-ready"))
            if after.get("body") != new_body:
                raise RuntimeError("Post-PATCH readback body mismatch")
        except Exception as exc:
            if mode == "final-ready":
                try:
                    rec_pr = _fetch_pr()
                    r_body = rec_pr.get("body") or ""
                    _, r_counts, r_blocks = parse_markers(
                        r_body,
                        expected_head=head,
                        expected_receipt_sha256=actual_receipt_sha256,
                        expected_reviewer=reviewer_id,
                    )
                    owns_attempt = (
                        rec_pr.get("state") == "open"
                        and rec_pr["head"]["sha"] == head
                        and rec_pr["base"]["sha"] == base
                        and r_counts["pr-final-stamp"] == 1
                        and r_counts["pr-final-stage"] == 1
                        and "\n".join(r_blocks["pr-final-stamp"]["lines"]) == receipt_text
                        and r_blocks["pr-final-stage"]["lines"][0].rstrip("\r")
                        == "Final status: FINAL_READY"
                    )
                    if not owns_attempt:
                        raise RuntimeError("withdrawal skipped (state or attempt changed)")
                    r_lines = r_body.split("\n")
                    r_eol = _line_eol(r_lines, r_blocks["pr-final-stage"]["start"], r_body)
                    withdrawn = _replace_stage_line(
                        r_lines, r_blocks["pr-final-stage"], r_eol, "WITHHELD"
                    )
                    _patch_body(withdrawn)
                    w_after = _fetch_pr()
                    w_body = w_after.get("body") or ""
                    _, w_counts, w_blocks = parse_markers(
                        w_body,
                        expected_head=head,
                        expected_receipt_sha256=actual_receipt_sha256,
                        expected_reviewer=reviewer_id,
                    )
                    if (
                        not w_after.get("updated_at")
                        or w_after.get("state") != "open"
                        or w_after["head"]["sha"] != head
                        or w_after["base"]["sha"] != base
                        or w_body != withdrawn
                        or w_counts["pr-final-stamp"] != 1
                        or "\n".join(w_blocks["pr-final-stamp"]["lines"]) != receipt_text
                        or w_blocks["pr-final-stage"]["lines"][0].rstrip("\r")
                        != "Final status: WITHHELD"
                    ):
                        raise RuntimeError("withdrawal readback verification failed")
                except Exception as w_exc:
                    raise RuntimeError(
                        f"{exc}; UNCERTAIN PUBLIC READINESS — withdrawal unverified ({w_exc})"
                    ) from exc
                raise RuntimeError(f"{exc}; withdrawn back to WITHHELD and verified") from exc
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
    pub_p.add_argument("--receipt-sha256", required=True)
    pub_p.add_argument("--reviewer", required=True)
    pub_p.add_argument("--expected-check-id", dest="expected_check_ids", action="append", type=int, default=[])
    pub_p.add_argument("--packet", type=Path, help="Sealed packet dir (required for --mode final-ready) to bind repo, PR, base/head, claim, and required checks")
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
            try:
                body_text = _read_utf8_exact(packet_dir / "body.md")
            except OSError:
                body_text = ""
            try:
                raw_meta = json.loads(_read_utf8_exact(packet_dir / "pr.json"))
                pr_meta = raw_meta if isinstance(raw_meta, dict) else {}
            except (OSError, json.JSONDecodeError):
                pr_meta = {}
            packet_head = pr_meta.get("head") if isinstance(pr_meta.get("head"), str) else ""
            if args.head and packet_head and args.head != packet_head:
                err_res = {
                    "passed": False,
                    "head": args.head,
                    "checks": {
                        "packet_manifest": [
                            f"--head {args.head} != packet pr.json head {packet_head}"
                        ]
                    },
                }
                if args.json:
                    print(json.dumps(err_res, indent=2))
                else:
                    print(f"FAIL packet_manifest\n  - {err_res['checks']['packet_manifest'][0]}")
                return 1
            head = args.head or packet_head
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
        bound_req_checks: list[tuple[str, int | None]] | None = None
        if args.packet is not None:
            m_errs = verify_packet_manifest(args.packet)
            if m_errs:
                raise RuntimeError("Invalid sealed packet: " + "; ".join(m_errs))
            p_meta = json.loads(_read_utf8_exact(args.packet / "pr.json"))
            if (
                p_meta.get("repo") != args.repo
                or p_meta.get("number") != args.pr
                or p_meta.get("head") != args.head
                or p_meta.get("base") != args.base
                or p_meta.get("claim_sha256") != args.claim_sha
            ):
                raise RuntimeError("Sealed packet metadata does not match publish repo/pr/head/base/claim_sha")
            raw_req = p_meta.get("required_checks")
            if not isinstance(raw_req, list):
                raise RuntimeError("Sealed packet pr.json missing 'required_checks' list")
            bound_req_checks = []
            for item in raw_req:
                if not isinstance(item, dict) or "context" not in item or "app_id" not in item:
                    raise RuntimeError("Sealed packet pr.json has malformed 'required_checks' entry")
                ctx = item["context"]
                aid = item["app_id"]
                if not isinstance(ctx, str) or not ctx.strip():
                    raise RuntimeError("Sealed packet pr.json has empty 'context' in required_checks")
                if aid is not None and (isinstance(aid, bool) or not isinstance(aid, int)):
                    raise RuntimeError("Sealed packet pr.json has invalid 'app_id' in required_checks")
                bound_req_checks.append((ctx, aid))
        elif args.mode == "final-ready":
            parser.error("--packet is required when --mode final-ready")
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
            expected_check_ids=args.expected_check_ids,
            expected_required_checks=bound_req_checks,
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
