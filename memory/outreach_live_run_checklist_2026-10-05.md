# Outreach — first SUPERVISED live run: design + approval checklist

- **Target:** `makehumancommunity/mpfb2` (only shortlist entry, `memory/outreach_config.toml`)
- **Written:** 2026-10-05, Session 051. Design only. Nothing in this file has been executed.
- **Design reference:** `memory/outreach_loop_design_2026-09-11.md` §4a item 2. The shortlist expands only after one clean supervised live run.
- **Out of scope:** `src/patchward/outreach.py` and `memory/outreach_config.toml` are unchanged. `dry_run` stays the only outreach mode. This run uses the existing `patchward scan` / `patchward fix` CLI by hand. The outreach loop does not run it.

---

## 0. Read this first: three facts from the code that shape the whole design

Each of these was checked against source at `4d31716` on 2026-10-05.

1. **`patchward fix` publishes by itself.** On every *verified* fix it pushes the branch and opens a draft PR (`cli.py` ~L505, `PRPublisher.publish`). It has no `--no-publish` flag. The push target is the **`[github]` owner/repo in the config**, not the clone's `origin`. So editing the clone's remotes does **not** protect anything.
2. **`.env` is loaded no matter which directory you run from.** `load_config()` calls `load_dotenv()` with no path. python-dotenv then searches upward from `src/patchward/config.py`, so `D:\Dev\Projects\Patchward\.env` is always found. That file currently holds non-empty `ANTHROPIC_API_KEY` and `GITHUB_TOKEN`. Because load_dotenv does **not** override variables that are already set, a variable set in the shell wins.
3. **`patchward scan` calls the Anthropic API too.** If `cfg.anthropic_api_key` is non-empty and there are findings, scan runs `ScannerSubagent.triage`. "Scan-only" therefore needs an explicit guard.

**The guards, used in every stage until Stage 4:**

| Guard | How | Verified by |
|---|---|---|
| G1: no GitHub credential | `$env:GITHUB_TOKEN = " "` in the shell. Whitespace is set, so `.env` can't override it, and CredentialProxy strips it to empty. A tokenless push runs with `credential.helper=` reset and fails loudly. It does not borrow Git Credential Manager | preflight prints `github_token_active: False` |
| G2: invalid push target | `[github] owner = "patchward-offline-guard-invalid"`, `repo = "no-such-repo"` in the run config | preflight prints the target |
| G3: no LLM in Stage 1 | `anthropic_api_key = ""` under `[patchward]` in the Stage 1 config. A key present in the file beats the env/.env fallback | preflight prints `anthropic_key_active: False` |
| G4: no tracing egress | `tracing_enabled = false` | preflight prints it |
| G5: no Semgrep metrics | `$env:SEMGREP_SEND_METRICS = "off"` (`scanner.py` does not pass `--metrics=off`) | echo it |

G1 and G2 together mean a verified fix in Stage 2 must end in `[PR] Publish failed` (expected and required). The branch only persists locally. **If Stage 2 ever prints `[PR] Opened` or `[PR] Already open`, that is an incident. See Stage 2 STOP.**

G1–G3 were tested in a cloud clone on 2026-10-05 with a simulated `.env`. With the shell variable unset, `.env` won (`github_token_active: True`). With `" "`, it read False. The PowerShell `" "` behaviour has not been tested on Yehor's machine yet. That is exactly why the preflight runs before every stage.

---

## Pre-checks (before Stage 1)

**P1. mpfb2's policy on automated / AI-generated PRs.** Read from a fresh clone of `mpfb2` (master `d0a32e57`, 2026-10-04):
- `CONTRIBUTING.md`: "Contributions are obviously welcome. The easiest way to contribute is to simply make a pull request." It also says contributed code is assumed GPL ("code will be assumed to be contributed under GPL"), and "You are obviously only allowed to contribute code that you own or are permitted to share."
- `.github/pull_request_template.md`: "Make a description of your changes. If they are intended to solve an open issue, please include a link to the issue."
- `README.md`: no mention of automated or AI-generated contributions.
- **Stated policy on automated / AI-generated PRs: none found.** That isn't the same as permission. Stage 4's PR body says plainly that the fix was tool-generated and human-reviewed.

**P2. Prior history with this maintainer (git evidence, mpfb2 `origin/master`):**
- `b180c313`: "Merge pull request #398 from yehorcallmedai-maker/repomend/fix-bandit.B101-all", merged by Joel Palmius on 2026-07-03, ancestor of master.
- `768fd888`: "Merge pull request #399 from yehorcallmedai-maker/repomend/fix-bandit.loose-scripts", merged by Joel Palmius on 2026-07-03, ancestor of master.
- In total, 10 merge commits from `yehorcallmedai-maker/*` branches sit on master. The most recent is #403, on 2026-07-05.

**P3. Viability risk: maybe nothing is left to fix.** #398 already replaced `assert` statements and `random.randrange` in `src/mpfb/entities/rig.py` (B101/B311), and #399 touched `src/loose_scripts/`. The remaining Bandit/Semgrep findings may be zero or only low-value. **Stage 1's result decides whether mpfb2 is still a viable target.** If it isn't, stop and log it. Expanding the shortlist is a separate decision.

**P4. Branch naming has changed.** #398/#399 used `repomend/fix-bandit.*` (RepoMend was Patchward's earlier name). Current Patchward names fix branches `patchward/fix-<sanitized-fingerprint>-<6hex>` (`fix_worktree.py` L82/L98). **Decision for Yehor before Stage 4:** push the tool's branch name as is (recommended, since it's honest about origin), or rename it.

**P5. Test-path filter gap.** `fix` skips findings under a `tests/` directory or in files named `test_*.py` / `*_test.py`. mpfb2 keeps its tests in **`test/`** (singular), so findings there would *not* be filtered out. Stage 1 review must exclude them by hand.

**P6. `fix` has no per-run cap.** It processes **every** actionable finding (the cap `max_findings_per_repo` only applies to `batch`). Stage 1's count therefore sets Stage 2's API cost and blast radius.

---

## One-time setup (Yehor, PowerShell)

```powershell
# Work area OUTSIDE both repos, so nothing here can be committed by accident
New-Item -ItemType Directory -Force D:\Dev\Projects\_live_runs | Out-Null
cd D:\Dev\Projects\_live_runs
git clone https://github.com/makehumancommunity/mpfb2.git mpfb2
git -C mpfb2 rev-parse HEAD          # record this SHA in the run record
git -C mpfb2 status --short          # must print nothing
```

Stage 1 config. **G3 is on**, so there is no LLM:

```powershell
@'
[patchward]
repo_path = "D:/Dev/Projects/_live_runs/mpfb2"
semgrep_rules = "p/python"
db_path = "D:/Dev/Projects/_live_runs/live_run_state.db"
tracing_enabled = false
anthropic_api_key = ""

[github]
owner = "patchward-offline-guard-invalid"
repo = "no-such-repo"
base_branch = "master"

[verifier]
timeout_seconds = 120

[fix_gen]
max_turns = 10
'@ | Set-Content -Encoding utf8 D:\Dev\Projects\_live_runs\stage1_scan.toml
```

Preflight script. It prints the guard state and never prints a secret:

```powershell
@'
import sys
from pathlib import Path
from patchward.config import load_config
from patchward.credential_proxy import CredentialProxy
cfg = load_config(Path(sys.argv[1]))
p = CredentialProxy().load()
print("anthropic_key_active:", bool(cfg.anthropic_api_key))
print("github_token_active :", bool(p._creds.get("GITHUB_TOKEN")))
print("push_target         :", f"{cfg.github.owner}/{cfg.github.repo}")
print("tracing_enabled     :", cfg.tracing_enabled)
print("repo_path           :", cfg.repo_path)
'@ | Set-Content -Encoding utf8 D:\Dev\Projects\_live_runs\preflight.py
```

---

## Stage 1: scan only, on the local clone

**Visible to mpfb2 maintainers:** no. **Sends source to an LLM:** no (G3).
**Network:** reads only. Semgrep downloads the `p/python` ruleset, and pip-audit / osv-scanner query public vulnerability databases with package names. With G5 set, Semgrep sends no metrics.

**Approval to start:** Yehor says "approve Stage 1".

```powershell
cd D:\Dev\Projects\Patchward
$env:GITHUB_TOKEN = " "
$env:SEMGREP_SEND_METRICS = "off"
.\.venv\Scripts\python.exe D:\Dev\Projects\_live_runs\preflight.py D:\Dev\Projects\_live_runs\stage1_scan.toml
```
**Proceed only if** the preflight prints exactly `anthropic_key_active: False`, `github_token_active : False`, `push_target : patchward-offline-guard-invalid/no-such-repo` and `tracing_enabled : False`.

```powershell
.\.venv\Scripts\patchward.exe scan --config D:\Dev\Projects\_live_runs\stage1_scan.toml 2>&1 | Tee-Object D:\Dev\Projects\_live_runs\stage1_scan_output.txt
git -C D:\Dev\Projects\_live_runs\mpfb2 status --short      # must still print nothing
git -C D:\Dev\Projects\_live_runs\mpfb2 worktree list       # must list only the main checkout
```

**What must be true to proceed to Stage 2:**
- `[patchward] Scan complete. Findings: N` is printed, with no `Triage summary` line (that line would mean the LLM ran, so G3 failed).
- Both `semgrep` and `bandit` actually ran. A `not found on PATH` error is a STOP until they're installed.
- After excluding by hand anything under `test/` (P5), at least **1** and at most **5** actionable findings remain, and each one is something a maintainer would plausibly want fixed. Yehor marks each kept finding in the run record.
- The clone is still clean, with no leftover worktrees.

**STOP if:** any preflight line is wrong; a `Triage summary` appears; the clone is dirty afterwards; there are 0 actionable findings (target not viable: log it and end the run); or there are more than 5 actionable findings. In that last case `fix` would process all of them (P6), so a scoped run needs its own design first.
**Rollback:** nothing external happened. To reset, delete `live_run_state.db` and run `git -C ...\mpfb2 worktree prune`.

---

## Stage 2: fix generation, local only

**Visible to mpfb2 maintainers:** no, provided G1 and G2 hold.
**This stage sends public mpfb2 source code (GPL-licensed) to the Anthropic API**, together with the scanner findings, for Fix-Gen. Severity `error` findings always use Opus, whatever the config says. Others use `fix_model`.

**Approval to start:** Yehor says "approve Stage 2". He has seen the Stage 1 finding list and the count N.

Make the Stage 2 config. It is the same as Stage 1 but **G3 is removed**, so the key comes from the environment or `.env`:

```powershell
(Get-Content D:\Dev\Projects\_live_runs\stage1_scan.toml) -notmatch '^anthropic_api_key' | Set-Content -Encoding utf8 D:\Dev\Projects\_live_runs\stage2_fix.toml
cd D:\Dev\Projects\Patchward
$env:GITHUB_TOKEN = " "
$env:SEMGREP_SEND_METRICS = "off"
.\.venv\Scripts\python.exe D:\Dev\Projects\_live_runs\preflight.py D:\Dev\Projects\_live_runs\stage2_fix.toml
```
**Proceed only if** the preflight prints `anthropic_key_active: True`, `github_token_active : False` and `push_target : patchward-offline-guard-invalid/no-such-repo`.

```powershell
.\.venv\Scripts\patchward.exe fix --config D:\Dev\Projects\_live_runs\stage2_fix.toml --log D:\Dev\Projects\_live_runs\stage2_run.ndjson 2>&1 | Tee-Object D:\Dev\Projects\_live_runs\stage2_fix_output.txt
git -C D:\Dev\Projects\_live_runs\mpfb2 branch --list "patchward/*"
```

**What must be true to proceed to Stage 3:**
- Every verified fix shows `[OK] Branch persisted: patchward/fix-...` **followed by** `[PR] Publish failed: ...`. That failure is G1/G2 working as designed.
- At least one branch is listed under `patchward/*`.
- `stage2_run.ndjson` exists and has one verifier record per finding.

**STOP (incident) if** any line reads `[PR] Opened` or `[PR] Already open`. Then:
1. Do not run anything else.
2. Open the URL it printed and close the PR, with a one-line comment saying it was opened in error by a test run.
3. Log the incident in STRATEGY.md before any other work.

**STOP (no incident) if:** 0 fixes verified (log the gate reasons; the target may still be viable later), or the run errors out before scanning.
**Rollback:** for each branch, `git -C ...\mpfb2 branch -D <branch>` and `git -C ...\mpfb2 worktree prune`. The API calls can't be undone. They've been made, and the cost is visible in the Anthropic console.

---

## Stage 3: Yehor reviews the diff and the three-gate receipt

**Visible to mpfb2 maintainers:** no. **Network:** none.

**Approval to start:** automatic after Stage 2 passes. Nothing leaves the machine here.

```powershell
cd D:\Dev\Projects\_live_runs\mpfb2
git log --oneline master..<branch>
git diff master...<branch> --stat
git diff master...<branch>
Select-String -Path ..\stage2_run.ndjson -Pattern '"gate_1"|"gate_2"|"gate_3"|verification_status'
```

**Per branch, every box must be ticked or the branch is dropped:**
- [ ] Gate 1 (rescan clean) = `pass`
- [ ] Gate 2 (diff inside the finding's line range) = `pass`
- [ ] Gate 3 (test suite) = `pass`, **or** `skip` with a reason Yehor accepts. mpfb2's tests run inside Blender (`test/execute_tests_headless.bash`), so a `skip` is likely. In that case the PR body must say the tests were not run.
- [ ] Yehor has read every changed line and can explain why it is correct, in his own words.
- [ ] The diff changes behaviour only where the finding requires it: no reformatting, no unrelated edits.
- [ ] No file under `test/` was touched (P5).
- [ ] The commit is signed off by Yehor (`git log -1 --format=%B <branch>`). If it isn't, amend it before Stage 4.

**STOP if** any box stays unticked for every branch. **Rollback:** delete the branch locally (see Stage 2).

---

## Stage 4: draft PR, opened by Yehor's own hand, never by the tool

**Visible to mpfb2 maintainers: yes.** This is the only external act in the whole run.

**Approval to start:** Yehor decides per branch, after Stage 3, and has settled P4 (the branch name).

```powershell
cd D:\Dev\Projects\_live_runs\mpfb2
git remote add fork https://github.com/yehorcallmedai-maker/mpfb2.git    # fork exists (checked 2026-10-05)
git fetch origin
git rebase origin/master <branch>     # if it conflicts: git rebase --abort, STOP
git push fork <branch>
```
Then, in the browser, open a **draft** PR from `yehorcallmedai-maker:<branch>` into `makehumancommunity:master`. Fill in the repo's template ("Description"), and include these lines:
- what the finding was (rule ID, file, line);
- that the fix was generated by Patchward (an automated tool) and reviewed line by line by Yehor before submission;
- the gate results, including that Gate 3 was skipped/not run if that is what happened.

Keep it a draft until Yehor has re-read the PR page as a maintainer would see it. Then mark it ready.

**STOP if:** the rebase conflicts; the PR page shows any file Stage 3 didn't review; or the fork's branch differs from the reviewed branch (`git rev-parse <branch>` ≠ the SHA on the PR page).
**Rollback:** close the PR with a short courteous comment, then `git push fork --delete <branch>`.

---

## After the run: record, then decide

Append to STRATEGY.md: mpfb2 SHA scanned, N findings, which ones were kept, verified/failed counts with gate reasons, whether G1–G5 held (quote the preflight output), each PR's URL and status, and every STOP that fired.
The shortlist expands only if this run was **clean**: no incident STOP, at least one PR reviewed and opened by hand, and all guards held. That is design §4a item 2.
