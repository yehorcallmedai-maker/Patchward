# KS-TRACE: OUTREACH-P1-S1
# | design: memory/outreach_loop_design_2026-09-11.md §3 (architecture), §4a (locked answers)
# | assumption: Session 1 is a DRY-RUN SKELETON. This module plans; it never acts.
# | test: tests/test_outreach.py
"""
Outreach loop — Phase 1, Session 1: dry-run skeleton.

What this module does:
  1. Checks the STOP kill-switch file FIRST, before reading anything else.
  2. Loads the Yehor-maintained shortlist config (the only way a repo enters scope).
  3. Plans what a live run WOULD do for each eligible shortlisted repo.
  4. Appends one record per planned action to an append-only stats log.
  5. Generates a file-based digest from the stats log (read-only over stats/config).

What this module deliberately does NOT do (hard prohibitions, enforced by
tests/test_outreach.py's source-scan tests):
  - no mail-provider API, no code-host API, no version-control commands
  - no network access of any kind, no subprocesses
  - no repo discovery: targets come only from the config shortlist
  - no send path of any kind

There is no live mode. ``mode = "dry_run"`` is the only value the config
loader accepts; anything else is refused. Adding a live mode is a separate,
later, explicitly-approved change.
"""
from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from patchward.run_log import RunLog

# ---------------------------------------------------------------------------
# Paths (all relative to the Patchward repo root)
# ---------------------------------------------------------------------------

DEFAULT_CONFIG_PATH = Path("memory/outreach_config.toml")
DEFAULT_STOP_PATH = Path("memory/OUTREACH_STOP")
DEFAULT_STATS_PATH = Path("runs/outreach/stats.jsonl")
DEFAULT_DIGEST_DIR = Path("runs/outreach")

# Phase 1 locked values (design §4a). Anything else is refused.
ALLOWED_CADENCES = {"weekly": timedelta(days=7)}
ALLOWED_DIGESTS = {"file"}
ALLOWED_MODES = {"dry_run"}

_TOP_KEYS = {"outreach", "repo"}
_OUTREACH_KEYS = {"cadence", "digest", "mode"}
_REPO_KEYS = {"owner", "name", "paused"}


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class OutreachConfigError(ValueError):
    """Config file is missing, malformed, or holds a value Phase 1 does not allow."""


class NotOnShortlist(PermissionError):
    """A repo was requested that is not on the config shortlist."""


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RepoEntry:
    owner: str
    name: str
    paused: bool = False

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class OutreachConfig:
    cadence: str
    digest: str
    mode: str
    repos: tuple[RepoEntry, ...]

    @property
    def cadence_window(self) -> timedelta:
        return ALLOWED_CADENCES[self.cadence]

    def shortlist_slugs(self) -> set[str]:
        return {r.slug for r in self.repos}


def _require_str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OutreachConfigError(f"{where} must be a non-empty string")
    if "/" in value or value != value.strip():
        raise OutreachConfigError(f"{where} must not contain '/' or surrounding spaces")
    return value


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> OutreachConfig:
    """Load and strictly validate the shortlist config. Unknown keys are refused."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise OutreachConfigError(f"config not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise OutreachConfigError(f"config is not valid TOML: {exc}") from exc

    unknown = set(raw) - _TOP_KEYS
    if unknown:
        raise OutreachConfigError(f"unknown top-level keys: {sorted(unknown)}")

    section = raw.get("outreach")
    if not isinstance(section, dict):
        raise OutreachConfigError("missing [outreach] section")
    unknown = set(section) - _OUTREACH_KEYS
    if unknown:
        raise OutreachConfigError(f"unknown [outreach] keys: {sorted(unknown)}")

    cadence = section.get("cadence")
    if cadence not in ALLOWED_CADENCES:
        raise OutreachConfigError(f"cadence must be one of {sorted(ALLOWED_CADENCES)}, got {cadence!r}")
    digest = section.get("digest")
    if digest not in ALLOWED_DIGESTS:
        raise OutreachConfigError(f"digest must be one of {sorted(ALLOWED_DIGESTS)}, got {digest!r}")
    mode = section.get("mode")
    if mode not in ALLOWED_MODES:
        raise OutreachConfigError(f"mode must be one of {sorted(ALLOWED_MODES)}, got {mode!r}")

    repos_raw = raw.get("repo", [])
    if not isinstance(repos_raw, list) or not repos_raw:
        raise OutreachConfigError("shortlist is empty: at least one [[repo]] entry is required")

    repos: list[RepoEntry] = []
    seen: set[str] = set()
    for i, entry in enumerate(repos_raw):
        if not isinstance(entry, dict):
            raise OutreachConfigError(f"[[repo]] #{i} is not a table")
        unknown = set(entry) - _REPO_KEYS
        if unknown:
            raise OutreachConfigError(f"[[repo]] #{i} unknown keys: {sorted(unknown)}")
        owner = _require_str(entry.get("owner"), f"[[repo]] #{i} owner")
        name = _require_str(entry.get("name"), f"[[repo]] #{i} name")
        paused = entry.get("paused", False)
        if not isinstance(paused, bool):
            raise OutreachConfigError(f"[[repo]] #{i} paused must be true or false")
        repo = RepoEntry(owner=owner, name=name, paused=paused)
        if repo.slug in seen:
            raise OutreachConfigError(f"duplicate shortlist entry: {repo.slug}")
        seen.add(repo.slug)
        repos.append(repo)

    return OutreachConfig(cadence=cadence, digest=digest, mode=mode, repos=tuple(repos))


# ---------------------------------------------------------------------------
# Kill switch + shortlist guard
# ---------------------------------------------------------------------------

def stop_requested(stop_path: Path = DEFAULT_STOP_PATH) -> bool:
    """True if the STOP file exists. Existence alone is the signal; contents are ignored."""
    return stop_path.exists()


def require_shortlisted(config: OutreachConfig, slug: str) -> RepoEntry:
    """Return the shortlist entry for ``owner/name`` or raise NotOnShortlist."""
    for repo in config.repos:
        if repo.slug == slug:
            return repo
    raise NotOnShortlist(f"{slug!r} is not on the outreach shortlist; refusing")


# ---------------------------------------------------------------------------
# Planning (pure — no I/O)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlannedAction:
    repo: str
    would_do: str
    reason: str


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def plan_run(
    config: OutreachConfig,
    history: list[dict[str, Any]],
    now: datetime,
) -> tuple[list[PlannedAction], list[PlannedAction]]:
    """
    Decide, per shortlisted repo, whether a live run WOULD happen now.

    Returns (planned, skipped). Only records with ``mode == "live"`` count
    against the cadence window, so repeated dry runs never consume it.
    """
    planned: list[PlannedAction] = []
    skipped: list[PlannedAction] = []
    window = config.cadence_window

    for repo in config.repos:
        # Guard is redundant by construction, kept so any future change that
        # feeds repos from elsewhere hits the refusal path.
        require_shortlisted(config, repo.slug)

        if repo.paused:
            skipped.append(PlannedAction(repo.slug, "nothing", "paused in config"))
            continue

        last_live = [
            ts for rec in history
            if rec.get("repo") == repo.slug and rec.get("mode") == "live"
            and (ts := _parse_ts(rec.get("timestamp"))) is not None
        ]
        if last_live and now - max(last_live) < window:
            skipped.append(PlannedAction(
                repo.slug, "nothing",
                f"live run within {config.cadence} window (last {max(last_live).isoformat()})",
            ))
            continue

        planned.append(PlannedAction(
            repo.slug,
            "run existing `patchward` scan -> fix -> draft-PR pipeline (NOT executed: dry run)",
            f"eligible under {config.cadence} cadence",
        ))
    return planned, skipped


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RunResult:
    status: str  # "stopped" | "planned"
    planned: tuple[PlannedAction, ...] = ()
    skipped: tuple[PlannedAction, ...] = ()


def run(
    config_path: Path = DEFAULT_CONFIG_PATH,
    stop_path: Path = DEFAULT_STOP_PATH,
    stats_path: Path = DEFAULT_STATS_PATH,
    now: datetime | None = None,
) -> RunResult:
    """
    One dry-run pass. The STOP check is the first statement: when the STOP
    file exists, nothing else is read, planned, or written.
    """
    if stop_requested(stop_path):
        return RunResult(status="stopped")

    now = now or datetime.now(tz=timezone.utc)
    config = load_config(config_path)
    log = RunLog(stats_path)
    planned, skipped = plan_run(config, log.records(), now)

    for action, outcome in [(a, "planned") for a in planned] + [(s, "skipped") for s in skipped]:
        log.append({
            "repo": action.repo,
            "timestamp": now.isoformat(),
            "mode": config.mode,
            "outcome": outcome,
            "would_do": action.would_do,
            "reason": action.reason,
            "pr_opened": False,
            "pr_url": None,
        })
    return RunResult(status="planned", planned=tuple(planned), skipped=tuple(skipped))


# ---------------------------------------------------------------------------
# Digest (reads stats only; writes one new digest file only)
# ---------------------------------------------------------------------------

def generate_digest(
    stats_path: Path = DEFAULT_STATS_PATH,
    digest_dir: Path = DEFAULT_DIGEST_DIR,
    now: datetime | None = None,
) -> Path:
    """
    Summarise the stats log into ``digest_dir/digest_<UTC-timestamp>.md``.

    Reads the stats log; never writes to it, never reads or writes the config.
    Refuses to overwrite an existing digest file.
    """
    now = now or datetime.now(tz=timezone.utc)
    records = RunLog(stats_path).records()

    by_repo: dict[str, dict[str, int]] = {}
    for rec in records:
        counts = by_repo.setdefault(str(rec.get("repo")), {"planned": 0, "skipped": 0, "pr_opened": 0})
        outcome = rec.get("outcome")
        if outcome in ("planned", "skipped"):
            counts[outcome] += 1
        if rec.get("pr_opened") is True:
            counts["pr_opened"] += 1

    modes = sorted({str(r.get("mode")) for r in records}) or ["none"]
    lines = [
        f"# Outreach digest — {now.strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        f"- Records in stats log: {len(records)}",
        f"- Modes seen: {', '.join(modes)}",
        f"- PRs opened: {sum(c['pr_opened'] for c in by_repo.values())}",
        "",
    ]
    if by_repo:
        lines += ["| Repo | Planned | Skipped | PRs opened |", "|---|---|---|---|"]
        lines += [
            f"| {repo} | {c['planned']} | {c['skipped']} | {c['pr_opened']} |"
            for repo, c in sorted(by_repo.items())
        ]
    else:
        lines.append("No runs recorded yet.")
    lines.append("")

    digest_dir.mkdir(parents=True, exist_ok=True)
    out = digest_dir / f"digest_{now.strftime('%Y%m%dT%H%M%SZ')}.md"
    with out.open("x", encoding="utf-8") as fh:  # "x": never overwrite
        fh.write("\n".join(lines))
    return out


# ---------------------------------------------------------------------------
# Entry point: python -m patchward.outreach [run|digest]
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else "run"
    if command == "run":
        result = run()
        if result.status == "stopped":
            print(f"STOP file present ({DEFAULT_STOP_PATH}); exiting without doing anything.")
            return 0
        print(f"DRY RUN: {len(result.planned)} planned, {len(result.skipped)} skipped. Nothing executed.")
        for a in result.planned:
            print(f"  would run: {a.repo} — {a.would_do}")
        for s in result.skipped:
            print(f"  skipped:   {s.repo} — {s.reason}")
        return 0
    if command == "digest":
        print(f"Digest written: {generate_digest()}")
        return 0
    print("usage: python -m patchward.outreach [run|digest]", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
