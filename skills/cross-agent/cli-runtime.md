# CLI profile evidence

1. Configured `read-only`, `no-network` (formerly `execution`, still read as that
   spelling) and `full` profiles require explicit host evidence. Native
   CLI presence, a model name or login state is insufficient. `requires-live-probe`
   and `unavailable` configurations never silently become supported.
2. The extracted command builders preserve the embedded source's explicit model/effort,
   permissions and child environment contracts. They have fake-CLI fixture coverage;
   this standalone candidate has no native version/install/invocation matrix.
3. The bundled `config/default.json` marks the Claude Code and Codex profiles `read-only`,
   `no-network` and `full` `supported` on the owner's attestation; it is not probe
   evidence. Replace it with an explicit `--config` where that attestation does not hold.
   No production execution policy is shipped. Codex `no-network` needs its own host policy,
   not the orchestrator one: `family: codex`,
   `local_actions: ["read", "write-workspace"]`, `delegation_blocked: true`,
   `config_isolated: true`, `repo` equal to the resolved `workspace`, and non-empty
   `fresh_evidence`. A Claude Code policy (`family: claude-code`, `orchestrate`) makes
   the launcher return `UNAVAILABLE: execution needs verified scoped host policy`. The
   Codex `no-network` child runs with `-s workspace-write` (`sandbox_mode="workspace-write"`
   on resume). That sandbox permits file edits in the workspace and local test runs, but
   in an observed run it gave no network (`pnpm install`, `gh` and `git fetch` fail) and
   no write access to `.git` (`git commit` fails); the child then returns
   `USER_INPUT_REQUIRED` and may leave partial artifacts such as a package-manager store.
   Do not assign Codex a task that needs network, dependency installation or commits.
   Claude Code `no-network` is an orchestrator profile: the host policy lists `read`,
   `write-workspace` and `orchestrate`, with `delegation_blocked: true`; config is not
   isolated, because the child loads user, project and local settings (hooks, skills,
   instructions). It runs with `acceptEdits`, prompts denied, and `--tools` equal to
   `--allowedTools` (workspace tools, `Agent` and `Skill`), so inherited settings cannot
   add a tool; no MCP servers and no web tools. The launcher stays blocked inside it.
   Codex refuses a `workspace` outside a git work tree (`Not inside a trusted directory`)
   unless `--skip-git-repo-check` is passed: the launcher passes it for `full` only, so an
   execution run may use a scratch directory, while `read-only` and `no-network` need a
   git workspace: otherwise the launcher returns `UNAVAILABLE` before it starts Codex, with the
   advice to run `git init` and make a first commit in the folder or use a workspace inside a repository, and
   `run --dry-run` shows the same result (the check sits in `_profile_policy`). The flag on `codex exec resume` is not verified against a live CLI.
   The `full` profile needs no host `policy`: the bundled config marks it `supported` on the
   owner's attestation. Codex `full` runs with `-s danger-full-access`
   (`sandbox_mode="danger-full-access"` on resume), so network, `.git` writes and writes
   outside the workspace are not blocked by the sandbox. Claude Code `full` uses the
   `no-network` tools plus `WebFetch` and `WebSearch`, keeps MCP servers denied
   (`--strict-mcp-config`, `mcp__*` disallowed) and is not sandboxed for Bash. Neither flag
   set is verified against a live CLI. The launcher starts the child in `workspace`, passes
   secrets by name only and blocks nested entry; the write limit outside `workspace` is
   cooperative and stated in the brief.
   `claude -p` reports neither model nor effort fields, and its `modelUsage` also lists
   subagent models. The requested model's presence there is a necessary condition; the
   identity rests on the launcher's own `--model` flag and is recorded as
   `model_basis: launch-flag+modelUsage` (`provider` when the envelope names the model).
   A Claude Code resume and `identity_attested` pin session and model only, because
   effort is never reported. Usage records `skills_note: not detected` for execution and
   `disabled by policy` for read-only. A trusted host may attest bounded local workspace
   actions only after checking isolation, delegation denial and fresh/resume behavior.
   Unknown combinations return `UNAVAILABLE`. Verify a profile in a scratch repository,
   for Codex and Claude Code alike: run one fresh execution and write down in
   `fresh_evidence` what it showed (CLI version, bounded writes, denied delegation,
   isolation); resume that session once and write down in `resume_evidence` that the same
   limits held. The launcher names an empty field as `missing_fields` and a field of the
   wrong type as `invalid_fields` in its `UNAVAILABLE` error and does not check what the text says. `codex exec --json` prints
   no model or effort. The launcher reads them from the last `turn_context` of the
   child's rollout
   (`<CODEX_HOME or HOME/.codex>/sessions/*/*/*/rollout-*-<thread_id>.jsonl`) and records
   `model_basis: provider-rollout`. Without that file a Codex session stays non-resumable
   and `--session`/resume returns `UNAVAILABLE`; use `--new`. The same rollout's last
   `token_count` event gives `rate_limits` (`primary`, `secondary`, `plan_type`) in the
   run's `usage.json`; it is a snapshot after the run, `null` when that last event
   carries none or there is no such event, and there is no baseline, delta or warning
   threshold.
4. `--status` estimates a Claude Code session's tokens and cost from its transcripts,
   without writing anything: the main `<projects>/<slug>/<id>.jsonl` and every
   `<id>/subagents/agent-*.jsonl`, read line by line. It sums `message.usage` of
   assistant rows per `message.model`, counting each `message.id` (else `requestId`)
   once across the files as its copy with the largest `output_tokens`, so subagent rows
   a main file repeats count once. A row without valid `input_tokens`/`output_tokens`
   is not counted and sets `complete: false`; missing cache counters count as 0. An
   unreadable subagent file sets `complete: false` and is listed in `unread_files`; an
   unreadable main transcript gives a null estimate. Non-object rows are skipped. Cost uses
   the `cli_transport` price table with its cache-write and cache-hit rates; a model
   missing there makes `cost_usd` null and is listed in `unpriced_models`, and
   zero-usage rows such as `<synthetic>` are skipped. The result (`basis:
   transcript-estimate`) is not billing data, includes usage from before adoption and
   is null without a transcript; the exact launcher figures in `usage.json` are separate.
5. Native profile, actual provider identity, credits and billing require separate approved
   checks. Fake CLI tests prove process plumbing only; requested argv is not actual identity.
6. Voice. [Chytanka](https://github.com/ihororlovskyi/chytanka) is a macOS app that reads short
   agent summaries aloud in Ukrainian; its `UserPromptSubmit` hook asks for a paragraph at the end
   of the answer, which broke the JSON result.
   - `read-only`: a Codex child runs without that one hook, on a fresh run and on resume, through
     `-c hooks.state={"<source>:user_prompt_submit:<group>:<index>"={enabled=false}}`. The
     launcher speaks for the recipient instead, when the child starts (`Codex, cross-agent, раунд
     1. Починаю рев'ю. Модель gpt-6.2-sol, effort medium.`) and when it ends (`Знайдено два
     Important. Передаю результат автору.`). `scripts/voice_status.py` runs the adapter of the app
     installed in `/Applications` or `~/Applications`, never another script named in
     `hooks.json`, so the app's switches, voices and queue apply. Findings are counted only
     from one `Summary: Critical <n> | Important <n> | Minor <n>` line of the output; without it the
     status is `Відповідь готова`. Nothing is printed on stderr: `run --dry-run` shows the
     recipients, models and efforts before a run.
   - `no-network` and `full`: the child keeps every hook and speaks for itself through its own
     `Stop` hook. The brief puts the paragraph after the JSON object, and the launcher takes a
     trailing paragraph with a voice label off `output` and `review.md`; the raw event stream stays
     in `stdout.json`. Any other text after bare JSON still fails the run.
   - The hook is found in `<CODEX_HOME or HOME/.codex>/hooks.json` by its command, which must run
     the adapter of that installed app; its place there is the key. The launcher speaks only when
     `hooks.state` in `config.toml` holds a trust record of that hook that is not switched off,
     and `features.hooks` is not `false`. It
     reads the file with `tomllib`, so before Python 3.11 nothing is spoken. The hash is not
     recomputed.
   - Every other hook, another `UserPromptSubmit` hook or a `PreToolUse` guard included, keeps its
     trust and runs in every profile. Observed with Codex 0.180.0 on 2026-12-28: the argv of a
     `no-network` run, and of the same override in a read-only run and its resume; both synthetic
     hooks ran, the guard denied the read, and only the writer's answer had the paragraph.
     `-c features.hooks=false` is not used, because the guard did not run with it.
   - A missing app or a failing adapter changes neither the status nor the exit code; an adapter
     that hangs holds the launcher for at most 5 seconds per status. Claude Code `read-only` runs
     without hooks (`--safe-mode`).
7. Profile capabilities. "verified" marks a claim backed by a repository test or by an
   observation recorded in `CHANGELOG.md`; "not verified" marks a claim that rests only on
   the flags the launcher sets (checked against fake CLIs) or on no check at all.

   | Profile | Read workspace | Read outside workspace | Write | Network |
   | --- | --- | --- | --- | --- |
   | Codex `read-only` | not verified (`-s read-only`) | not verified | none by flag, not verified | not verified |
   | Codex `no-network` | not verified (`-s workspace-write`) | not verified | workspace write and `.git` denied, verified (observed run, `CHANGELOG.md`); write outside workspace not verified | none, verified (observed run, `CHANGELOG.md`) |
   | Claude Code `read-only` | not verified (`Read,Grep,Glob` only) | refused before launch for `required_roots`, verified by test; CLI boundary not verified | no write tool by flag, not verified | no web or MCP tool by flag, not verified |
   | Claude Code `no-network` | not verified | not verified | workspace tools by flag, not verified | web and MCP tools denied by flag, not verified |
   | Codex `full` | not verified (`-s danger-full-access`) | not verified | not verified (sandbox does not confine writes) | not verified (no sandbox network limit) |
   | Claude Code `full` | not verified | not verified | workspace tools and Bash by flag, not verified | `WebFetch`/`WebSearch` allowed by flag, MCP denied by flag, not verified |

   `required_roots` in the host JSON (see [configuration.md](configuration.md)) is checked
   against the Claude Code read-only profile before any process starts.
