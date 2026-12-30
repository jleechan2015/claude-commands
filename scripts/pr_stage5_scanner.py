#!/usr/bin/env python3
"""Optional read-only PR Stage 5 scan extending pr-owner-nudger.

Classifies open PRs deterministically and reports candidates for the existing
PR owner workflow. It never sends, types, queues, or merges.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import time
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from pr_owner_nudger import _ci_states, pr_status, repo_slug  # noqa: E402

NEEDS_CLOUD_REVIEW = "NEEDS_CLOUD_REVIEW"
WAITING_GRACE = "WAITING_GRACE"
NEEDS_HUMAN = "NEEDS_HUMAN"
SKIPPED_DRAFT = "SKIPPED_DRAFT"
SKIPPED_CLOSED = "SKIPPED_CLOSED"
NOT_READY = "NOT_READY"

ACTIONABLE_CLASSES = frozenset({NEEDS_CLOUD_REVIEW, NEEDS_HUMAN})
PROD_LINE_THRESHOLD = 150
DEFAULT_REVIEW_IDLE_MINUTES = 15

HOLD_LABELS = frozenset({
    "hold",
    "hold:operator",
    "do-not-merge",
    "do not merge",
    "blocked",
    "waiting",
    "waiting-human",
    "status:hold",
    "status:blocked",
    "status:waiting",
})

SENSITIVE_LABELS = frozenset({
    "prod-deploy",
    "production-deploy",
    "payments-switch",
    "payment-switch",
})

HOLD_TITLE_RE = re.compile(
    r"\[(?:blocked|hold|waiting(?:\s+human)?|wip|do[- ]not[- ]merge)\]",
    re.IGNORECASE,
)

NON_PROD_PATH_RES = (
    re.compile(r"(?:^|/)docs/", re.IGNORECASE),
    re.compile(r"\.(?:md|mdx|rst|adoc|txt|log)$", re.IGNORECASE),
    re.compile(
        r"(?:^|/)(?:README|CHANGELOG|CONTRIBUTING|LICENSE|NOTICE)(?:\.[^/]+)?$",
        re.IGNORECASE,
    ),
    re.compile(r"^\.(?:github|circleci|buildkite)/", re.IGNORECASE),
    re.compile(r"^\.gitlab-ci\.ya?ml$", re.IGNORECASE),
    re.compile(
        r"(?:^|/)(?:tests?|__tests__|spec|e2e|integration_tests|logs?|logging)/",
        re.IGNORECASE,
    ),
    re.compile(r"(?:^|/)test_[^/]+\.py$", re.IGNORECASE),
    re.compile(r"_test\.(?:py|go|rs|c|cc|cpp|h|swift|kt|java|rb|sh)$", re.IGNORECASE),
    re.compile(r"\.(?:test|spec)\.(?:[cm]?[jt]sx?|py|rb)$", re.IGNORECASE),
)

OPEN_PRS_QUERY = """
query($owner: String!, $repo: String!, $cursor: String) {
  repository(owner: $owner, name: $repo) {
    pullRequests(states: OPEN, first: 50, after: $cursor, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number
        title
        body
        state
        isDraft
        url
        headRefName
        headRefOid
        baseRefName
        mergeable
        mergeStateStatus
        reviewDecision
        baseRepository { nameWithOwner }
        headRepository { nameWithOwner }
        labels(first: 100) { nodes { name } pageInfo { hasNextPage } }
        files(first: 100) {
          nodes { path additions deletions }
          pageInfo { hasNextPage }
        }
        commits(last: 1) {
          nodes {
            commit {
              oid
              committedDate
              authoredDate
              statusCheckRollup {
                contexts(first: 100) {
                  pageInfo { hasNextPage }
                  nodes {
                    ... on CheckRun {
                      name status conclusion startedAt
                      checkSuite { createdAt app { slug } workflowRun { workflow { databaseId } } }
                    }
                    ... on StatusContext { state }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def is_non_prod_path(path: str) -> bool:
    """Return True for docs, CI, tests, or logging-only paths."""
    normalized = (path or "").replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    normalized = normalized.lstrip("/")
    if not normalized:
        return False
    return any(pattern.search(normalized) for pattern in NON_PROD_PATH_RES)


def _hold_or_sensitive_reason(pr: Dict[str, Any]) -> Optional[str]:
    labels = [
        str(item.get("name", "")).strip().lower()
        for item in ((pr.get("labels") or {}).get("nodes") or [])
        if isinstance(item, dict)
    ]
    for label in labels:
        if label in HOLD_LABELS:
            return f"hold_label:{label}"
        if label in SENSITIVE_LABELS:
            return f"sensitive_label:{label}"

    title = str(pr.get("title") or "")
    hold_match = HOLD_TITLE_RE.search(title)
    if hold_match:
        return f"hold_title:{hold_match.group(0).lower()}"

    return None


def ci_status_from_node(node: Dict[str, Any]) -> str:
    """Evaluate exact-head CI rollup using pr_owner_nudger._ci_states."""
    commits = ((node.get("commits") or {}).get("nodes") or [])
    if not commits:
        return "no_checks_observed"
    commit = (commits[-1] or {}).get("commit") or {}
    if commit.get("oid") != node.get("headRefOid"):
        return "stale_head"
    rollup = commit.get("statusCheckRollup")
    if rollup is None:
        return "no_checks_observed"
    contexts = rollup.get("contexts") or {}
    if (contexts.get("pageInfo") or {}).get("hasNextPage"):
        return "incomplete"
    states = _ci_states(contexts.get("nodes") or [])
    if states & {"ACTION_REQUIRED", "CANCELLED", "ERROR", "FAILURE", "STALE", "STARTUP_FAILURE", "TIMED_OUT"}:
        return "failing"
    if states & {"EXPECTED", "IN_PROGRESS", "PENDING", "QUEUED", "REQUESTED", "WAITING"}:
        return "pending"
    if states - {"SUCCESS", "NEUTRAL", "SKIPPED"}:
        return "unavailable"
    if "SUCCESS" not in states:
        return "no_checks_observed"
    if node.get("mergeStateStatus") == "BLOCKED":
        return "unverified_required_checks"
    return "reported_success"


def _to_rest_pr(node: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "number": node.get("number"),
        "state": "open" if str(node.get("state", "")).upper() == "OPEN" else "closed",
        "title": node.get("title") or "",
        "body": node.get("body") or "",
        "labels": (node.get("labels") or {}).get("nodes") or [],
        "head": {"ref": node.get("headRefName") or "", "sha": node.get("headRefOid") or ""},
        "base": {"ref": node.get("baseRefName") or ""},
    }


def compute_diff_stats(node: Dict[str, Any]) -> Tuple[Optional[int], bool, Optional[str]]:
    """Return (prod_lines, non_prod_only, error_reason)."""
    files_obj = node.get("files")
    if not isinstance(files_obj, dict):
        return None, False, "diff_stats_unavailable"
    if (files_obj.get("pageInfo") or {}).get("hasNextPage"):
        return None, False, "diff_files_truncated"
    nodes = files_obj.get("nodes")
    if not isinstance(nodes, list):
        return None, False, "diff_stats_unavailable"
    prod_lines = 0
    non_prod_only = bool(nodes)
    for item in nodes:
        if not isinstance(item, dict):
            return None, False, "diff_stats_unavailable"
        path = str(item.get("path") or "")
        additions = item.get("additions")
        deletions = item.get("deletions")
        if not isinstance(additions, int) or not isinstance(deletions, int) or additions < 0 or deletions < 0:
            return None, False, "diff_stats_unavailable"
        if not is_non_prod_path(path):
            prod_lines += additions + deletions
            non_prod_only = False
    return prod_lines, non_prod_only, None


def compute_fingerprint(finding: Dict[str, Any]) -> str:
    """Identify repeated findings across read-only scans."""
    payload = {
        "repo": finding["repo"],
        "number": finding["number"],
        "head_sha": finding["head_sha"],
        "classification": finding["classification"],
        "reason": finding["reason"],
        "prod_lines": finding["prod_lines"],
        "non_prod_only": finding["non_prod_only"],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def validate_review_idle_minutes(value: Any) -> float:
    """Validate non-negative finite review_idle_minutes config value."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("review_idle_minutes must be a non-negative finite number")
    return float(value)


def _last_commit_epoch(node: Dict[str, Any]) -> Optional[float]:
    """Return Unix epoch of the latest head commit (committedDate, else authoredDate)."""
    commits = ((node.get("commits") or {}).get("nodes") or [])
    if not commits:
        return None
    commit = (commits[-1] or {}).get("commit") or {}
    if commit.get("oid") != node.get("headRefOid"):
        return None
    raw = commit.get("committedDate") or commit.get("authoredDate")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def classify_pr(
    repo: str,
    node: Dict[str, Any],
    *,
    now: Optional[float] = None,
    review_idle_minutes: float = DEFAULT_REVIEW_IDLE_MINUTES,
) -> Dict[str, Any]:
    """Deterministically classify a GitHub GraphQL pullRequest node."""
    idle_minutes = validate_review_idle_minutes(review_idle_minutes)
    current_time = time.time() if now is None else now
    slug = repo_slug(repo)
    number = int(node["number"])
    head_sha = str(node.get("headRefOid") or "")
    title = str(node.get("title") or "")
    url = str(node.get("url") or f"https://github.com/{slug}/pull/{number}")
    ci_status = ci_status_from_node(node)
    prod_lines, non_prod_only, diff_error = compute_diff_stats(node)
    last_commit_at = _last_commit_epoch(node)
    idle_seconds = round(current_time - last_commit_at, 1) if last_commit_at is not None else None

    def result(classification: str, reason: str) -> Dict[str, Any]:
        finding = {
            "repo": slug,
            "number": number,
            "url": url,
            "title": title,
            "head_sha": head_sha,
            "ci_status": ci_status,
            "mergeable": node.get("mergeable"),
            "merge_state_status": node.get("mergeStateStatus"),
            "review_decision": node.get("reviewDecision"),
            "prod_lines": prod_lines,
            "non_prod_only": non_prod_only,
            "last_commit_at": last_commit_at,
            "idle_seconds": idle_seconds,
            "review_idle_minutes": idle_minutes,
            "classification": classification,
            "reason": reason,
        }
        finding["fingerprint"] = compute_fingerprint(finding)
        return finding

    if str(node.get("state", "")).upper() != "OPEN":
        return result(SKIPPED_CLOSED, "not_open")
    if node.get("isDraft") is True:
        return result(SKIPPED_DRAFT, "draft")

    hold_reason = _hold_or_sensitive_reason(node)
    if hold_reason:
        return result(NEEDS_HUMAN, hold_reason)

    if node.get("mergeable") != "MERGEABLE" or node.get("mergeStateStatus") != "CLEAN":
        return result(NOT_READY, "not_mergeable_clean")
    if ci_status != "reported_success":
        return result(NOT_READY, f"ci_{ci_status}")
    if node.get("reviewDecision") == "CHANGES_REQUESTED":
        return result(NOT_READY, "changes_requested")

    labels_obj = node.get("labels") or {}
    if (labels_obj.get("pageInfo") or {}).get("hasNextPage"):
        return result(NEEDS_HUMAN, "labels_truncated")
    if diff_error:
        return result(NEEDS_HUMAN, diff_error)
    if prod_lines is not None and prod_lines > PROD_LINE_THRESHOLD:
        return result(NEEDS_HUMAN, "prod_lines_over_150")

    stage5_passed = pr_status(_to_rest_pr(node)) == "final_ready"
    if not stage5_passed:
        idle_threshold_seconds = idle_minutes * 60.0
        if idle_threshold_seconds > 0:
            if last_commit_at is None:
                return result(NEEDS_CLOUD_REVIEW, "missing_stage5_review_receipt_commit_time_unavailable")
            if current_time - last_commit_at < idle_threshold_seconds:
                return result(WAITING_GRACE, "review_idle_grace_window")
        return result(NEEDS_CLOUD_REVIEW, "missing_stage5_review_receipt")

    eligible_reason = "docs_ci_tests_logging_only" if non_prod_only else "prod_lines_le_150"
    # Scanner classifications are advisory; the existing owner workflow
    # remains responsible for the Stage 5 decision and merge authorization.
    return result(NEEDS_CLOUD_REVIEW, f"stage5_candidate_{eligible_reason}")


def _default_run(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)


def fetch_open_prs(
    repo: str,
    *,
    run: Callable[[Sequence[str]], subprocess.CompletedProcess] = _default_run,
) -> List[Dict[str, Any]]:
    """Fetch all open PR nodes for `repo` via GitHub GraphQL."""
    slug = repo_slug(repo)
    owner, name = slug.split("/")
    nodes: List[Dict[str, Any]] = []
    cursor: Optional[str] = None
    while True:
        cmd = [
            "gh", "api", "graphql", "--hostname", "github.com",
            "-f", f"query={OPEN_PRS_QUERY}",
            "-f", f"owner={owner}",
            "-f", f"repo={name}",
        ]
        if cursor:
            cmd.extend(["-f", f"cursor={cursor}"])
        proc = run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(f"gh api graphql failed for {slug}: rc={proc.returncode}")
        payload = json.loads(proc.stdout)
        if payload.get("errors"):
            raise RuntimeError(f"GitHub GraphQL returned errors for {slug}")
        pr_conn = payload["data"]["repository"]["pullRequests"]
        batch = pr_conn.get("nodes") or []
        nodes.extend(batch)
        page_info = pr_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            raise ValueError("missing GitHub pagination cursor")
    # Updates can move a PR across pages during the scan.
    return list({pr["number"]: pr for pr in nodes}.values())


def configured_repos(config: Dict[str, Any], cli_repos: Optional[Sequence[str]] = None) -> List[str]:
    raw = list(cli_repos) if cli_repos else list(config.get("repos") or [])
    if not raw:
        for target in config.get("targets") or []:
            if isinstance(target, dict) and target.get("repo"):
                raw.append(target["repo"])
    seen: Set[str] = set()
    repos: List[str] = []
    for item in raw:
        slug = repo_slug(str(item))
        if slug not in seen:
            seen.add(slug)
            repos.append(slug)
    return repos


def run_scan(
    config: Dict[str, Any],
    *,
    apply: bool = False,
    repos_override: Optional[Sequence[str]] = None,
    fetch_fn: Callable[[str], List[Dict[str, Any]]] = fetch_open_prs,
) -> List[Dict[str, Any]]:
    """Report current candidates without contacting a coordinator or merging."""
    if apply and config.get("enabled") is not True:
        return [{"status": "disabled"}]

    review_idle_minutes = validate_review_idle_minutes(
        config.get("review_idle_minutes", DEFAULT_REVIEW_IDLE_MINUTES)
    )
    repos = configured_repos(config, repos_override)
    if not repos:
        return [{"status": "no_repos_configured"}]

    results: List[Dict[str, Any]] = []
    now = datetime.now(timezone.utc).timestamp()

    for repo in repos:
        try:
            pr_nodes = fetch_fn(repo)
        except (OSError, RuntimeError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            results.append({"repo": repo, "status": "fetch_error", "error": type(exc).__name__})
            continue

        for node in pr_nodes:
            finding = classify_pr(repo, node, now=now, review_idle_minutes=review_idle_minutes)
            report = finding["classification"] in ACTIONABLE_CLASSES
            results.append({**finding, "action": "report_only" if report else "skipped"})
    return results


def _emit(event: Dict[str, Any]) -> None:
    print(json.dumps({"time": datetime.now(timezone.utc).isoformat(), **event}), flush=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--apply", action="store_true",
                        help="Apply enabled scan configuration and report candidates without sending")
    parser.add_argument("--repo", action="append", dest="repos",
                        help="Override configured repos (repeatable)")
    args = parser.parse_args(argv)

    try:
        config = json.loads(args.config.read_text())
        if not isinstance(config, dict):
            raise ValueError("expected a configuration object")
        events = run_scan(config, apply=args.apply, repos_override=args.repos)
        for event in events:
            _emit(event)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        _emit({"status": "blocked_configuration_or_state"})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
