# KS-TRACE: OUTREACH-P1-S1
# | design: memory/outreach_loop_design_2026-09-11.md §3, §4a
# | test: this file
"""
Outreach loop — Session 1 dry-run skeleton tests.

Proves (not assumes):
  - STOP file present -> run() exits before reading config or writing stats.
  - Repo not on shortlist -> refused.
  - Config accepts only Phase 1 locked values (weekly / file / dry_run).
  - The module source contains no forbidden imports or calls (AST + token scan,
    with strings and comments stripped so the docstring's own prohibition list
    does not count as a hit).
  - No network: run() and generate_digest() succeed with socket creation disabled.
  - Digest reads stats, never writes back to stats or config.
  - The committed repo config parses and matches §4a.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import socket
import tokenize
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import patchward.outreach as outreach
from patchward.outreach import (
    NotOnShortlist,
    OutreachConfigError,
    generate_digest,
    load_config,
    main,
    plan_run,
    require_shortlisted,
    run,
    stop_requested,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "src" / "patchward" / "outreach.py"
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)

VALID_CONFIG = """
[outreach]
cadence = "weekly"
digest = "file"
mode = "dry_run"

[[repo]]
owner = "makehumancommunity"
name = "mpfb2"
paused = false
"""


@pytest.fixture
def paths(tmp_path: Path) -> dict[str, Path]:
    cfg = tmp_path / "outreach_config.toml"
    cfg.write_text(VALID_CONFIG, encoding="utf-8")
    return {
        "config": cfg,
        "stop": tmp_path / "OUTREACH_STOP",
        "stats": tmp_path / "out" / "stats.jsonl",
        "digest_dir": tmp_path / "out",
    }


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


# ---------------------------------------------------------------------------
# STOP kill switch
# ---------------------------------------------------------------------------

def test_stop_file_halts_before_anything_else(paths, monkeypatch):
    paths["stop"].write_text("", encoding="utf-8")
    # Point config at a path that does not exist: if run() read it, it would raise.
    missing_cfg = paths["config"].parent / "does_not_exist.toml"

    def _boom(*_a, **_k):
        raise AssertionError("load_config must not be called when STOP is present")

    monkeypatch.setattr(outreach, "load_config", _boom)
    monkeypatch.setattr(outreach, "RunLog", _boom)
    before = _snapshot(paths["config"].parent)

    result = run(missing_cfg, paths["stop"], paths["stats"], now=NOW)

    assert result.status == "stopped"
    assert result.planned == () and result.skipped == ()
    assert not paths["stats"].exists()
    assert _snapshot(paths["config"].parent) == before


def test_stop_is_the_first_statement_in_run():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run")
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
    first = body[0]
    assert isinstance(first, ast.If)
    assert isinstance(first.test, ast.Call) and first.test.func.id == "stop_requested"


def test_stop_file_contents_irrelevant(tmp_path):
    stop = tmp_path / "OUTREACH_STOP"
    assert stop_requested(stop) is False
    stop.write_text("anything at all", encoding="utf-8")
    assert stop_requested(stop) is True


def test_main_reports_stop(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "OUTREACH_STOP").write_text("", encoding="utf-8")
    assert main(["run"]) == 0
    assert "STOP file present" in capsys.readouterr().out
    assert not (tmp_path / "runs").exists()


# ---------------------------------------------------------------------------
# Shortlist refusal
# ---------------------------------------------------------------------------

def test_repo_not_on_shortlist_is_refused(paths):
    cfg = load_config(paths["config"])
    assert require_shortlisted(cfg, "makehumancommunity/mpfb2").name == "mpfb2"
    with pytest.raises(NotOnShortlist):
        require_shortlisted(cfg, "someone-else/random-repo")
    with pytest.raises(NotOnShortlist):
        require_shortlisted(cfg, "mpfb2")  # bare name is not a slug match


def test_run_only_plans_shortlisted_repos(paths):
    result = run(paths["config"], paths["stop"], paths["stats"], now=NOW)
    assert result.status == "planned"
    assert [a.repo for a in result.planned] == ["makehumancommunity/mpfb2"]
    recorded = {json.loads(l)["repo"] for l in paths["stats"].read_text().splitlines()}
    assert recorded == {"makehumancommunity/mpfb2"}


# ---------------------------------------------------------------------------
# Config validation — Phase 1 locked values only
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad, fragment", [
    (VALID_CONFIG.replace('"weekly"', '"daily"'), "cadence"),
    (VALID_CONFIG.replace('"file"', '"telegram"'), "digest"),
    (VALID_CONFIG.replace('"dry_run"', '"live"'), "mode"),
    (VALID_CONFIG.replace("paused = false", 'paused = "no"'), "paused"),
    ("discover = true\n" + VALID_CONFIG, "unknown top-level"),
    (VALID_CONFIG.replace('mode = "dry_run"', 'mode = "dry_run"\nauto_send = true'), "unknown [outreach]"),
    (VALID_CONFIG.replace("paused = false", "paused = false\ntoken = \"x\""), "unknown keys"),
    (VALID_CONFIG.split("[[repo]]")[0], "shortlist is empty"),
    (VALID_CONFIG + '\n[[repo]]\nowner = "makehumancommunity"\nname = "mpfb2"\n', "duplicate"),
    (VALID_CONFIG.replace('owner = "makehumancommunity"', 'owner = "a/b"'), "owner"),
    (VALID_CONFIG.replace('name = "mpfb2"', 'name = ""'), "name"),
    ("[outreach\n", "not valid TOML"),
    ('[[repo]]\nowner="a"\nname="b"\n', "missing [outreach]"),
    ('repo = [1]\n[outreach]\ncadence="weekly"\ndigest="file"\nmode="dry_run"\n', "not a table"),
])
def test_config_rejects_non_phase1_values(tmp_path, bad, fragment):
    p = tmp_path / "c.toml"
    p.write_text(bad, encoding="utf-8")
    with pytest.raises(OutreachConfigError, match=re.escape(fragment)):
        load_config(p)


def test_config_missing_file(tmp_path):
    with pytest.raises(OutreachConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


def test_committed_repo_config_matches_locked_design():
    cfg = load_config(REPO_ROOT / "memory" / "outreach_config.toml")
    assert cfg.cadence == "weekly"
    assert cfg.digest == "file"
    assert cfg.mode == "dry_run"
    assert [r.name for r in cfg.repos] == ["mpfb2"]
    assert all(not r.paused for r in cfg.repos)


# ---------------------------------------------------------------------------
# Planning / cadence
# ---------------------------------------------------------------------------

def test_paused_repo_is_skipped(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(VALID_CONFIG.replace("paused = false", "paused = true"), encoding="utf-8")
    planned, skipped = plan_run(load_config(p), [], NOW)
    assert planned == [] and skipped[0].reason == "paused in config"


def test_dry_runs_do_not_consume_cadence_window(paths):
    run(paths["config"], paths["stop"], paths["stats"], now=NOW)
    second = run(paths["config"], paths["stop"], paths["stats"], now=NOW + timedelta(hours=1))
    assert len(second.planned) == 1


def test_recent_live_record_skips_until_window_passes(paths):
    cfg = load_config(paths["config"])
    history = [
        {"repo": "makehumancommunity/mpfb2", "mode": "live", "timestamp": (NOW - timedelta(days=3)).isoformat()},
        {"repo": "makehumancommunity/mpfb2", "mode": "live", "timestamp": "not-a-date"},
        {"repo": "makehumancommunity/mpfb2", "mode": "live", "timestamp": None},
    ]
    planned, skipped = plan_run(cfg, history, NOW)
    assert planned == [] and "window" in skipped[0].reason
    naive_old = [{"repo": "makehumancommunity/mpfb2", "mode": "live", "timestamp": "2026-09-01T00:00:00"}]
    planned, _ = plan_run(cfg, naive_old, NOW)
    assert len(planned) == 1


def test_run_records_are_dry_run_and_never_open_prs(paths):
    run(paths["config"], paths["stop"], paths["stats"], now=NOW)
    recs = [json.loads(l) for l in paths["stats"].read_text().splitlines()]
    assert recs and all(r["mode"] == "dry_run" and r["pr_opened"] is False and r["pr_url"] is None for r in recs)


def test_stats_log_is_append_only(paths):
    run(paths["config"], paths["stop"], paths["stats"], now=NOW)
    first = paths["stats"].read_bytes()
    run(paths["config"], paths["stop"], paths["stats"], now=NOW + timedelta(minutes=5))
    assert paths["stats"].read_bytes().startswith(first)


# ---------------------------------------------------------------------------
# Digest: reads stats, never writes back
# ---------------------------------------------------------------------------

def test_digest_never_writes_to_stats_or_config(paths):
    run(paths["config"], paths["stop"], paths["stats"], now=NOW)
    before = _snapshot(paths["config"].parent)

    out = generate_digest(paths["stats"], paths["digest_dir"], now=NOW + timedelta(minutes=1))

    after = _snapshot(paths["config"].parent)
    new_files = set(after) - set(before)
    assert new_files == {str(out.relative_to(paths["config"].parent))}
    assert {k: v for k, v in after.items() if k in before} == before  # nothing pre-existing changed
    text = out.read_text(encoding="utf-8")
    assert "makehumancommunity/mpfb2" in text and "PRs opened: 0" in text


def test_digest_source_never_touches_config():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "generate_digest")
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    assert not names & {"load_config", "DEFAULT_CONFIG_PATH", "DEFAULT_STOP_PATH"}
    attrs = {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    assert not attrs & {"write_text", "write_bytes", "unlink", "rename", "replace", "append_batch_result"}
    # The stats log is only ever read: every RunLog(...) use is RunLog(...).records().
    runlog_uses = [
        n for n in ast.walk(fn)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)
        and isinstance(n.value.func, ast.Name) and n.value.func.id == "RunLog"
    ]
    assert runlog_uses and all(n.attr == "records" for n in runlog_uses)


def test_digest_empty_and_refuses_overwrite(tmp_path):
    out = generate_digest(tmp_path / "none.jsonl", tmp_path / "d", now=NOW)
    assert "No runs recorded yet." in out.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        generate_digest(tmp_path / "none.jsonl", tmp_path / "d", now=NOW)


def test_digest_counts_pr_opened_records(tmp_path):
    stats = tmp_path / "s.jsonl"
    stats.write_text(json.dumps({"repo": "o/r", "mode": "live", "outcome": "planned", "pr_opened": True}) + "\n")
    text = generate_digest(stats, tmp_path, now=NOW).read_text(encoding="utf-8")
    assert "PRs opened: 1" in text and "| o/r | 1 | 0 | 1 |" in text


# ---------------------------------------------------------------------------
# No network, no forbidden imports or calls
# ---------------------------------------------------------------------------

def test_run_and_digest_work_with_network_disabled(paths, monkeypatch):
    def _no_net(*_a, **_k):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", _no_net)
    monkeypatch.setattr(socket, "create_connection", _no_net)
    monkeypatch.setattr(socket, "getaddrinfo", _no_net)
    assert run(paths["config"], paths["stop"], paths["stats"], now=NOW).status == "planned"
    generate_digest(paths["stats"], paths["digest_dir"], now=NOW)


ALLOWED_IMPORTS = {
    "__future__", "sys", "tomllib", "dataclasses", "datetime", "pathlib", "typing",
    "patchward.run_log",
}


def test_module_imports_only_allowlisted_modules():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    assert imported <= ALLOWED_IMPORTS, f"unexpected imports: {imported - ALLOWED_IMPORTS}"
    # Dynamic import escape hatches are also forbidden.
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert not calls & {"__import__", "exec", "eval", "compile"}


FORBIDDEN_CODE_PATTERNS = [
    r"gmail", r"googleapiclient", r"\bgoogle\b", r"smtplib", r"\bimaplib\b",
    r"\brequests\b", r"\bhttpx\b", r"\burllib\b", r"\bhttp\.client\b", r"\bsocket\b", r"\baiohttp\b",
    r"\bsubprocess\b", r"\bos\.system\b", r"\bos\.popen\b", r"\bPopen\b",
    r"\bgh\b", r"\bgit\b", r"\bpush\b", r"github", r"pr_publisher", r"\bsend\w*\s*\(",
    r"\banthropic\b", r"\bdiscover\w*",
]


def _code_only(source: str) -> str:
    """Source with every string literal and comment removed."""
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in (tokenize.STRING, tokenize.COMMENT):
            continue
        if hasattr(tokenize, "FSTRING_MIDDLE") and tok.type in (
            tokenize.FSTRING_START, tokenize.FSTRING_MIDDLE, tokenize.FSTRING_END,
        ):
            continue
        out.append(tok.string)
    return " ".join(out)


def test_module_code_contains_no_forbidden_calls():
    code = _code_only(MODULE_PATH.read_text(encoding="utf-8"))
    hits = {p: re.findall(p, code, flags=re.IGNORECASE) for p in FORBIDDEN_CODE_PATTERNS}
    hits = {p: h for p, h in hits.items() if h}
    assert not hits, f"forbidden tokens in outreach.py code: {hits}"


def test_forbidden_scan_actually_catches_violations():
    """Guard against a scanner that silently passes everything."""
    bad = "import subprocess\nsubprocess.run(['gh', 'pr', 'create'])\nclient.send_message(x)\n"
    code = _code_only(bad)
    assert re.search(r"\bsubprocess\b", code)
    assert re.search(r"\bsend\w*\s*\(", code)
    assert not re.search(r"\bgh\b", _code_only("x = 'gh'\n"))  # strings stripped by design


def test_main_dry_run_and_digest_via_cwd(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "outreach_config.toml").write_text(VALID_CONFIG, encoding="utf-8")
    assert main(["run"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN: 1 planned" in out and "Nothing executed." in out
    assert main(["digest"]) == 0
    assert "Digest written" in capsys.readouterr().out
    assert main(["bogus"]) == 2


def test_main_prints_skipped(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "outreach_config.toml").write_text(
        VALID_CONFIG.replace("paused = false", "paused = true"), encoding="utf-8")
    assert main([]) == 0
    assert "skipped:" in capsys.readouterr().out
