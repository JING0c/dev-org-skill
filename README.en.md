[简体中文](README.md) | **English**

# dev-org: A Skill for Claude, Codex and Gemini to Build Software as a Team

`dev-org` hands a sizable development request to a **multi-model coding team**. The current session acts as the Leader (project lead). It dispatches Claude Code, Codex, Antigravity (agy, which hosts Gemini and Claude models) and other CLIs as team members. The work moves through four phases: requirements, research and design, parallel development by groups, and integration and acceptance.

It rests on three principles:

- **The model that writes the code is not the model that reviews it.** For example, Codex writes the code and Gemini or Claude reviews it.
- **Test results count only if a script actually ran them.** The real exit code is what counts. A model saying "tests passed" is not evidence.
- **Only the reviewed commit gets merged.** The merge is bound to the reviewed SHA, so a commit that changed after review cannot be merged.

The package is self-contained and has no third-party Python dependencies. Copy it into any project, or install it with one command.

## What It Can Do

| Scenario | What you might say | What dev-org does |
| --- | --- | --- |
| Build a larger new feature | "Put a team together to build report export" | Clarifies requirements with you → splits the work into small features → groups develop in parallel on isolated branches → cross-model review → merges into the integration branch → runs the full test suite |
| Smaller change, still strictly reviewed | "Use the org workflow for this small feature too, with cross review" | Runs in **lightweight mode**: skips research and design review, but keeps isolated branches, real test runs, cross-model review and SHA-bound merges |
| Design for a new project or a large refactor | "Split the architecture by domain before we build" | Calls the built-in domain architect (read-only) for domain boundaries and an incremental migration plan, then starts development after you confirm |
| Check open-source options before choosing | "First see whether an open-source implementation already exists" | Has different models research 2–4 candidate projects and check license (GPL/AGPL code is excluded for closed-source commercial use), activity and cost of adaptation |
| Stuck on a hard bug | Triggered automatically after 3 failed fix attempts on the same problem | Brings in the debugging expert, who lists candidate causes before digging deeper and keeps "confirmed" separate from "suspected" |
| Release check before delivery | "Run a governance check before merging" | The governance and release inspector checks docs, tests, reproducible builds, rollback and more, then says whether it is ready to release |
| See which models work on this machine | "Take stock of the available models" | Runs `discover_models.py --smoke`, which actually calls each model and outputs a table of the ones that work |

**Not a good fit for:** small changes or questions a single agent can handle; running several Codex instances in parallel when you do not need layered review; a plain code review.

## Workflow at a Glance

```text
Phase 0  Inventory      Check the repo is clean → test which models work → pick lightweight or standard mode
Phase 1  Requirements   Two different models analyze the repo independently → questions for you → final requirements table (you confirm)
Phase 2  Design         Open-source research + license check → cross-reviewed design → feature table and file ownership (you confirm)
Phase 3  Development    One git worktree branch per small feature → developer implements → run_tests.py runs the real tests
                        → cross-model read-only review → if it fails, resume the original session to rework (escalate after 3 rounds)
                        → level-1 member approves → merge into the integration branch, bound to the reviewed SHA
Phase 4  Acceptance     Full test suite on the integration branch → clean up temporary worktrees and background processes → delivery report
```

You only need to decide a few things: the requirements table, the feature table, business trade-offs, new permissions or network access, and cases that hit the loop limit. The Leader handles routine errors, timeouts and a single model running out of quota by investigating or switching models.

**What you get at the end** is an integration branch `feature/<feature-name>` and a delivery report. The branch is never merged into your main branch or pushed to a remote; that is your call. The report contains:

- The full test command, environment versions and exit code
- Each small feature's branch, changed modules, models involved and rework history
- Open-source references and license conclusions
- Interaction points you should check by hand

## How the Team Is Organized

| Level | Who fills it | Responsibilities |
| --- | --- | --- |
| Leader | The current session | Takes stock of models, gathers requirements, decides the design, splits features, dispatches members, merges and accepts the work. Does not write business code itself |
| Level 1 | A strong model, one per parallel group | Reviews requirements and designs, makes small decisions within the group, gives the group's final review (read-only; approves or rejects only) |
| Level 2 | 2 per group, always different models | The developer writes code and tests. The test reviewer decides the test level and reviews the code read-only |
| Level 3 | 1 per group, the cheapest model | Runs tests with `run_tests.py`, collects logs, and carries out other explicit instructions |

Models are paired across **Claude, Codex and Gemini (including agy)** first. GLM, Kimi or DeepSeek are used only when all three are unavailable or out of quota. Every model name comes from that run's live inventory, never from memory.

## Safety and Reliability

- **Reviewers really are read-only:**
  - Claude runs with `--restricted --tools Read,Grep,Glob`, which ignores your local allow rules and MCP servers.
  - agy is denied file writes and command execution, and its log is audited afterward for any tool with side effects.
  - Codex runs in a `read-only` sandbox.
- **Test evidence is traceable.** Every test run is executed directly by `run_tests.py`. It records the commit SHA under test, environment versions, each command's real exit code, and the full log.
- **The wrong version cannot be merged.** `worktree.sh merge` requires `--expected-sha` and refuses to merge if the branch head differs from the reviewed SHA.
- **Nothing is left behind:**
  - Each member runs in its own process group. On timeout the whole group is cleaned up, so no orphan processes remain.
  - Before removing worktrees, a preflight checks all of them first. If it finds uncommitted changes or a detached commit, nothing is removed.
- **Your main branch is left alone.** dev-org never merges into your main branch or pushes to a remote. If the working tree has uncommitted changes, it asks you first.

## Package Contents

```text
dev-org-skill/                    # source directory can have any name; installed as dev-org/
├── README.md                     # Chinese readme
├── README.en.md                  # English readme (this file; for the repo page, not installed)
├── SKILL.md                      # Skill entry point (name: dev-org): four-level org + four-phase workflow + rules and self-check
├── scripts/
│   ├── discover_models.py        # inventory and smoke-test local models (skips fallback vendors when the main three work)
│   ├── run_member.py             # unified dispatcher for vendor CLIs: read-only isolation, timeout cleanup, command-failure detection, model-mismatch guard
│   ├── run_tests.py              # runs tests directly, without an LLM, and records the real exit codes
│   ├── worktree.sh               # group-level git worktree lifecycle (init/add/next/merge/status/cleanup)
│   └── install.sh                # one-command install into a target project (claude / agy / codex / all)
├── references/
│   ├── governance.md             # long-term project governance rules
│   ├── roles.md                  # four-level duties + 4 read-only experts (code review / domain architecture / debugging / governance)
│   ├── cli-guides.md             # tested CLI flags and pitfalls per vendor, plus notes for untested models
│   └── templates.md              # templates for requirements, research, feature table, member prompts and the delivery report
└── tests/
    └── test_dev_org.py           # offline regression tests (development only; not installed by install.sh)
```

> The skill's instructions and reference docs (`SKILL.md`, `references/`) are written in Chinese. The models all read Chinese, so this works fine in English-language projects. The README is the only file with an English version.

The scripts also work on their own, outside the full workflow. For example:

```bash
# Check which model CLIs on this machine actually respond
python3 scripts/discover_models.py --smoke

# Run tests in a directory and output JSON evidence with the SHA and exit codes
python3 scripts/run_tests.py --cwd <repo-path> --cmd "npm test" --version-cmd "node --version" \
  --log-dir ../.test-logs --name check --json-out ../.test-logs/check.json
```

## Installation

### Option 1: One-command install (recommended)

Run these from the package root (the directory containing this README), replacing `<project-path>` with your target project. The installed directory is named `dev-org`, matching `name: dev-org` in `SKILL.md`.

```bash
# Install for Claude Code (.claude/skills/dev-org/)
./scripts/install.sh <project-path> --target claude

# Install for Antigravity / Codex (.agents/skills/dev-org/)
./scripts/install.sh <project-path> --target agy

# Install for both Claude Code and Antigravity (add --exclude-local to keep it out of git)
./scripts/install.sh <project-path> --target all --exclude-local
```

An existing install is skipped by default; add `--force` to upgrade it. Start a new session afterward to load the skill.

### Option 2: Copy manually

Copy the files in the release manifest (`SKILL.md`, `README.md`, `references/*.md`, `scripts/*.py`, `scripts/*.sh`) into one of these locations, in a directory named `dev-org`. Option 1 is recommended: it copies only the manifest and never brings in `.git`, logs or tests.

- **Per project:** `<project>/.claude/skills/dev-org/` (Claude Code) or `<project>/.agents/skills/dev-org/` (Antigravity / Codex)
- **Global (all projects):** `~/.claude/skills/dev-org/` or `~/.agents/skills/dev-org/`

Then make the scripts executable: `chmod +x <target>/scripts/*.py <target>/scripts/*.sh`.

## Usage

In a new session, type `/dev-org`, or simply say something like "put a team together for this feature", "build this with the org workflow", or "have Claude and Codex build this together and cross-review it".

Before starting, the Leader confirms with you:

- The feature to build
- Who uses it and what value it brings
- Constraints and license requirements, such as whether the project is closed-source and commercial
- The test commands

It looks up whatever it can find in the repo first, then asks you to confirm.

**Workflow size:**
- **Lightweight mode:** one group, at most 3 small features, no new dependencies and no architecture changes. Skips the two-model requirements analysis, open-source research and design cross-review; the Leader does the final review.
- **Standard mode:** everything else, with all four phases.

Both modes keep isolated branches, real test evidence from `run_tests.py`, cross-model read-only review and SHA-bound merges.

## Requirements

No third-party Python dependencies and no hard-coded project paths. The target machine needs:

| Dependency | Version | Notes |
| --- | --- | --- |
| OS | macOS / Linux | Relies on POSIX process groups and signals; not tested on native Windows (WSL not tested either) |
| `bash` | 3.2+ | Tested with the bash 3.2.57 that ships with macOS |
| `python3` | 3.9+ | Tested on 3.9.6 |
| `git` | 2.31+ | `install.sh --exclude-local` uses `git rev-parse --path-format=absolute` (added in 2.31); tested on 2.54 |
| Model CLIs | At least one vendor signed in or configured via proxy | Tested: Claude Code 2.1.332, codex-cli 0.171, agy (2026-11 build); see `references/cli-guides.md` for others |

CLIs are looked up in this order: `PATH`, then `~/.local/bin`, then platform-specific candidates. For now the only platform-specific candidates are paths bundled inside macOS desktop apps, such as the `codex` shipped with ChatGPT.app and the `claude` shipped with the Claude desktop app. If a CLI is not found, add it to `PATH`.

## Development and Testing

After changing the scripts, run the offline regression tests from the package root. They call no real models and take about 10 seconds:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```
