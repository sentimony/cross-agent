# Cross Agent

Experimental standalone agent delegation plugin and skill for Claude Code, Codex, and
other AI coding agents.

Version: `v0.0.22`

The plugin version tracks the last release. The skill table lists the source
version for the next release.

## Plugins

| Plugin | Version | Skills |
| --- | --- | --- |
| [cross-agent](.) | 0.0.22 | cross-agent |

## Skills

| Skill | Version | Command | Description |
| --- | --- | --- | --- |
| [cross-agent](skills/cross-agent/SKILL.md) | 0.0.23 | `/cross-agent` | Delegate a consultation or an installed skill to another configured agent CLI, keeping task and provider session identity. |

## Overview

1. Consult another configured agent or delegate a host-installed skill while preserving
   compatible task, host session and provider session identity.
2. Use either bracket order, for example `cross-agent claude opus low [consult on this design]`
   or `cross-agent [example-skill issue-url --auto] claude opus low`.
   Arguments inside the brackets belong to the assigned skill. In every profile, including
   `full`, the brief tells the recipient to preserve decision gates and external approvals.
   Outer `--auto` is invalid.
3. Basic delegation has no workflow dependency. An installed owner adapter supplies
   optional domain rules, validates the result and performs domain intake.
4. Checkpoints for resuming work across sessions come from an optional, separately
   installed skill, which no longer looks for this launcher. To record delegated sessions
   in a checkpoint, save `status --json` to a file and pass it to that skill (see
   "Status" in [sessions.md](skills/cross-agent/sessions.md)).
5. Since `v0.0.7` the three manifests are back (`.claude-plugin/`, `.codex-plugin/`,
   `.antigravity-plugin/`). Claude Code 2.1.322 does accept a root `plugin.json`; the
   empty plugin seen earlier came from the marketplace's `git-subdir` source with
   `path: "."`, which installs only top-level files, and the marketplace will pin Claude
   Code entries with a `url` source. The 2026-11-07 host checks (Claude Code 2.1.319,
   Codex 0.166.0, Antigravity 1.5.2) covered the previous root-manifest layout. On
   2026-11-10 the three-manifest layout installed from the branch with Claude Code
   2.1.322 and Codex 0.167.0 (both skills at 0.0.7); invocation and Antigravity are not
   checked.
6. Since `v0.0.8` an execution run defaults to the `full` profile; `--mode no-network` or
   `--mode read-only` narrows it. `run`, `status`, `adopt`, `init-host`, `cancel` and `wait`
   build the host JSON from the repository; `show <file>` prints the answer text of a saved run; Antigravity models stay unavailable until a
   live probe.
7. Pass `--kind consultation` for read-only consultations, including on execution hosts.
8. An execution run can produce a Git patch from a dedicated linked worktree. Pass its
   starting commit as `--patch-base` and read the [patch capture contract](skills/cross-agent/protocol.md#patch-capture).

## Install

Claude Code:

```bash
claude plugin marketplace add sentimony/marketplace
claude plugin install cross-agent@sentimony
```

Codex:

```bash
codex plugin marketplace add sentimony/marketplace
codex plugin add cross-agent@sentimony
```

## Documentation

See [protocol](skills/cross-agent/protocol.md),
[skill context](skills/cross-agent/skill-context.md),
[configuration](skills/cross-agent/configuration.md) and
[extraction map](skills/cross-agent/extraction-map.md) and
[registry migration](skills/cross-agent/migration.md).

Local checks use Python standard library fixtures only:

```text
python3 -B scripts/run_tests.py
```

The same command runs in local CI with a private HOME/PATH, no inherited provider/auth
environment and no reachable native agent CLI. Fixture tests exercise public code only.

| Evidence | Local state |
| --- | --- |
| Plugin / skill versions | Platform manifests and skill metadata, versioned independently |
| Generic parser/session/protocol/resources | Credential-free unit and fake-CLI checks |
| Registry installation-root move | Synthetic public-module relocation fixture |
| Owner integration | Requires the separately supplied, compatible installed owner adapter |
| Native host installation and skill invocation | Three-manifest layout, 2026-11-10, `url` source from the branch: Claude Code 2.1.322 and Codex 0.167.0 install PASS (both skills at 0.0.7), invocation not checked; Antigravity not checked. Previous root-manifest layout, 2026-11-07: Claude Code, Codex and Antigravity install and invocation PASS |
| Provider resume / release pair | Unverified; separate approval and evidence required |

The delegation runtime creates no remote repositories, installs, logins or releases.
Live provider calls require explicit current authority.

Release preparation and immutable tags follow [the release checklist](docs/release.md).
The owner accepted unverified native coverage for the initial experimental release;
track the remaining evidence in [issue 31](https://github.com/sentimony/agentic-workflow/issues/31).
