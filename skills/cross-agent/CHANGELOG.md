# Changelog

## 0.0.25 - 2026-12-31

1. Describe the delegated report by its JSON fields, assignment language and calling agent.
   Keep hook-requested voice summaries separate from the parsed report.

## 0.0.24 - 2026-12-31

1. Report Codex MCP access as unverified and identify Claude Code's flag-based denial.
2. Refuse launches requiring verified MCP isolation until evidence is available.
3. Preserve the requirement on host refresh and compatible session re-adoption.
   Reject duplicate host JSON keys and refuse to refresh a non-regular host file.

## 0.0.23 - 2026-12-29

1. Enforce read-only launches and named resumes for explicit consultations.
2. Preserve writer permissions for execution hosts using free-text assignments.
3. Parse run selectors before resolving host permissions. Named resumes report
   corrupt registry data as a top-level `BLOCKED` with exit code 2 and reason
   `INCOMPATIBLE_SESSION: CORRUPT_REGISTRY` before recipient dispatch.

## 0.0.22 - 2026-12-28

1. A `read-only` Codex child runs without the `UserPromptSubmit` hook of Chytanka, so its spoken
   paragraph no longer lands in the answer or breaks the JSON result. The launcher speaks a
   short status of its own when the run starts and ends, beside the result. Every other hook,
   one that checks prompts or a `PreToolUse` guard included, keeps running (skills-aiassist#397).
2. A writer keeps all its hooks. Its spoken paragraph after the JSON object is taken off the
   result instead of failing it (skills-aiassist#397).
3. The brief no longer asks a child to ignore what hooks and user instruction files request; it
   asks for the language and format of the assignment inside `output` and says where a voice
   summary goes.
4. The reason `child result is not JSON v1` keeps up to 500 characters of the answer instead of
   80, so a refusal inside it stays readable (skills-aiassist#397).

## 0.0.21 - 2026-12-28

1. A Codex recipient that answers `BLOCKED` or `UNAVAILABLE` without one tool call gets
   `no_work: true` in its result, and `show` prints `no_work` in the header line. `SKILL.md`
   says that such a result is no verdict and no review round, to run the same brief once more
   with `--new` and to stop after the second one (skills-aiassist#419).
2. The brief asks the recipient to attempt the assignment first and to name the concrete
   obstacle and the command or file access that hit it (skills-aiassist#419).
3. The brief says that the calling agent reads the output and tells the recipient not to apply
   what hooks or user instruction files request for replies to a person: voice summaries,
   closing paragraphs, reply language and formatting (skills-aiassist#397, item 1).

## 0.0.20 - 2026-12-19

1. `run --dry-run` shows a session the run would resume without a known provider session
   as `blocked` with `resume identity unavailable`, the same refusal the run returns, no
   longer as `resume` (skills-aiassist#196).

## 0.0.19 - 2026-12-12

1. The bundled default names `gpt-6.2-sol` as the Codex default and `gemini-4-carbon` as
   the Antigravity default; `gpt-6.1-sol` and `gemini-4-argon` stay selectable. The alias
   `sol` resolves to `gpt-6.2-sol`, the new alias `carbon` to `gemini-4-carbon`, and the
   price table knows `gpt-6.2-sol` (skills-aiassist#329).
2. `configuration.md` describes the recipe "copy the bundled default and add one model", and
   the refusal for an unknown model or effort names the family, model and effort and says to
   allow it in `config/default.json` or `--config` (skills-aiassist#329).
3. A host policy evidence field of the wrong type (a list instead of a string) is reported as
   `invalid_fields` with the expected type, no longer as `missing_fields`; `protocol.md`
   shows the `no-network` `policy` block (skills-aiassist#305).
4. `INCOMPATIBLE_SESSION` names each differing field with the stored and requested value
   and how to align a profile or role difference; `PROVIDER_SESSION_OWNED` names the owning
   registry `session_id`; `sessions.md` covers continuing an adopted `no-network` session
   and previewing the continuation of an adopted session (skills-aiassist#306).
5. A refusal by the owner adapter keeps the cause: the result adds `owner_stage` and
   `owner_error` (adapter stderr or `reason`, redacted and cut to 500 characters, also in
   `run.log`), and the reviewer's `output` stays; `BLOCKED` dry-run sessions gain `detail`
   (skills-aiassist#313).
6. A review (role `review` or profile `read-only`) whose target identity differs from the
   previous run of the session it would resume starts a new task by default; `--session`,
   `--task` or `--new` continue as before, and so does a host JSON that names a
   `canonical_issue` (the host chose the task). The reservation refuses an implicit continuation
   (`TARGET_CHANGED`) when another run of the session finished with a different target after the
   selection. `run --dry-run` shows `target_changed`, the previous
   task and session, `earlier_runs` and `continue_with`; the result adds
   `continuation_skipped` and a warning (skills-aiassist#196).
7. Codex `full` runs pass `--skip-git-repo-check`, so a workspace outside git works;
   `SKILL.md` and `cli-runtime.md` state the separate `"role": "execution"` host file for an
   execution run and the git requirement of the other Codex profiles; when the launcher computes
   the target identity itself, only Codex recipients run outside git (skills-aiassist#350).
8. A Codex `read-only` or `no-network` run with a workspace outside a git repository returns
   `UNAVAILABLE` with the advice (`git init` and a first commit in the folder, or a workspace inside a repository)
   instead of failing at run time with `Not inside a trusted directory`; `run --dry-run`
   shows the same result (skills-aiassist#350).

## 0.0.18 - 2026-12-08

1. `--patch-base` captures the completed writer's changes from a dedicated linked worktree
   in a private patch file and records its base and SHA-256. A temporary index preserves
   the real index and leaves the branch refs untouched (skills-aiassist#302).

## 0.0.17 - 2026-12-08

1. The skill and the delegated brief preserve installed-skill decision gates and external
   approvals under every execution profile, including `full`. An inner `--auto` stays
   within the host's authorization (skills-aiassist#277).

## 0.0.16 - 2026-12-02

1. The skill names no skill of another plugin: the state transfer after
   `INCOMPATIBLE_SESSION` or `TIMEOUT` is described as an action with an optional,
   separately installed checkpoint skill, and the request syntax examples use a neutral
   skill name.
2. `sessions.md` documents the saved output of `status --json` as the delegated sessions
   file of a checkpoint tool (a `sessions` list whose rows carry eight named keys); a test
   pins those keys.

## 0.0.15 - 2026-12-01

1. An unclosed quote or a trailing backslash in the outer invocation tokens (agent, model,
   effort, flags) now says so and that the task text is not the cause; an apostrophe in the
   task text is accepted.
2. `run --dry-run` adds `session` to each available recipient: `action` (`resume`, `new`,
   `blocked`), `reason`, `task`, `session_id`, `cli_session_id` and `earlier_runs`, read from
   the registry without writing it (`preview_session` shares its decision code with
   `select_session`; several recipients are decided in order on one in-memory copy).
3. `SKILL.md` notes that a review of a new target starts a new task (`--task new`).

## 0.0.14 - 2026-11-21

1. `protocol.md` gains a "Result JSON" section: where the answer text (`results[i].output`),
   status, handoff, session IDs and artifacts lie for one and for several recipients, and what a
   run that stops early prints (request `20261117T2321`, issue skills-aiassist#120).
2. New subcommand `show <file>` prints the status and answer text of each recipient of a saved
   `run` stdout or of a `result.json`. Exit code 0 when every recipient is `COMPLETED`, 1
   otherwise, 2 (`BLOCKED`) when the file is missing, not JSON (an error text saved in its place)
   or not a run result.
3. `SKILL.md` tells how to read the answer after `run` and adds `show` to `argument-hint`.

## 0.0.13 - 2026-11-16

1. Refuse two recipients with the same family, model and effort (`duplicate recipient`) before
   any state change or launch; `--dry-run` refuses them too. Different models or efforts of one
   family stay allowed.
2. A host document that is not a JSON object is `BLOCKED` (exit 2), not a traceback.
3. `SKILL.md` notes that identical recipients are refused.

## 0.0.12 - 2026-11-15

1. `prepare` accepts an optional `brief_metrics` object next to `accepted` and `context`: it is
   stored on the run in the session state and shown in `--status` (`null` when absent); a
   non-object value is rejected naming the field.
2. The brief of a resumed run names the host-supplied rows `Prior dispositions (author per
   row)` (was `Prior host dispositions`); the rows pass through unchanged, and a row may carry
   `decided_by` (`host` or `owner`, an `owner` row with the date and the owner's words). Rows
   without `decided_by` are still accepted (request `20261112-1757`).
3. `SKILL.md` names `transfer-context` as an optional separately installed skill, now in
   `sentimony/skills`.

## 0.0.11 - 2026-11-14

1. `wait --timeout` accepts only a finite number of 0 or more; `cancel` also compares the
   process start time with the run's `started_at` and refuses a likely reused PID
   (`PID_MISMATCH`).

## 0.0.10 - 2026-11-13

1. Move the seven reference files from `references/` next to `SKILL.md` and update the links;
   no content change (request `20261111-2225`). `scripts/` and `config/` stay.

## 0.0.9 - 2026-11-13

1. Rewrite the `description` as a thesis followed by "Use when ..." with fewer tokens; no
   behavior change (requests `20261009-2359`, `20261111-2220`).

## 0.0.8 - 2026-11-12

1. Add the profiles `full` (the default for an execution run), `no-network` (the former
   `execution`, still read as that spelling) and `read-only`. `--mode` narrows the host
   profile and never widens it; a consultation or review host stays `read-only`
   (`20261106-2033`, `20261105-2203`).
2. Codex `full` runs with `-s danger-full-access`; Claude Code `full` adds `WebFetch` and
   `WebSearch` to the `no-network` tools and keeps MCP denied. Neither is verified against a
   live CLI. `full` needs no host `policy`; `no-network` still does.
3. Replace the bundled model set: `claude-opus-5-5`, `claude-sonnet-5-5`, `gpt-6.1-sol`,
   `gpt-6.1-terra`, and `gemini-4-argon`, `gemini-3.8-flash` (pending live probe), each with
   efforts `low`, `medium`, `high`. `claude-fable-5-1`, `xhigh` and `max` are gone from the
   default. A config written for 0.0.7 has no `full` profile and returns `UNAVAILABLE` for a
   default run until `full` is added.
4. Add the optional `subagent_models` field, `claude-haiku-5-5` and `gpt-6.1-lune` as
   subagent-only models, and the `lune` alias. The brief lists the allowed subagent models;
   the result records `subagents`. Default recipients skip families whose profile is not
   `supported`.
5. Add the subcommands `run`, `status`, `adopt`, `init-host`, `cancel` and `wait`, a
   host JSON built from the repository, separate `--task`/`--session`/`--new`,
   `--assignment-file -`, `--dry-run`, `status --json --session --active` and `result_path`
   in status rows. `--status` and `--adopt-cli-session` stay one more release
   (`20261106-2033`, `20261004-0011`).
6. Record `profile`, `granted` and `actions_observed` in every result and warn about the
   Codex `no-network` sandbox (`20261104-1109`).
7. Move the registry, adoption, status and cost-estimate text from `SKILL.md` to
   `references/sessions.md`.
8. Harden the new surface: the state directory must be a real directory with mode 700,
   `init-host --force` stages through an exclusive temporary file, `wait` exits 1 with
   `result_missing` when a run ended without a result path, and a `cancel` that lands
   before the child starts is recorded as `CANCELLED`.

## 0.0.7 - 2026-11-10

1. Name the bracketed assignment form in every request parse error, list the installed
   skill names when the first word is not one, and show a double-quoted dispatch example
   (`20261104-1532`).
2. Report the path, mode and owner in `UNAVAILABLE`/`UNSAFE_REGISTRY_PATH` registry errors;
   `--adopt-cli-session` without a request answers `BLOCKED` with the expected form
   (`20261104-1654`).
3. Warn in the dispatch result when `artifact_root` or `registry_path` lies under a
   temporary directory (`20261104-0624`).
4. Name the empty evidence fields as `missing_fields` when a profile policy is incomplete,
   and document how to verify a profile (`20261104-1631`).
5. Check the optional `required_roots` against the Claude Code read-only profile before
   launch, and add a profile capability table to `cli-runtime.md` that marks only
   evidenced limits as verified (`20261104-1616`).
6. Add `--label` (at most 40 characters, no control characters) stored on the run and shown
   in `--status` rows, and document the status row fields (`20261104-0010`).
7. Record the Codex `rate_limits` snapshot of the last `token_count` event in `usage.json`
   (`20261025-1722`).

## 0.0.6 - 2026-11-07

1. Name `transfer-context`, the new name of `context-transfer`, for handing state to a new session.

## 0.0.5 - 2026-11-07

1. Document that `registry_path` names a directory holding `registry.json` and
   `registry.lock`, and that the registry and artifact roots are created with
   `mkdir -m 700` (`20261104-1654`, text part).
2. The `BLOCKED` and `UNAVAILABLE` reasons show the bracketed assignment form and say that the
   first word in brackets is read as an installed skill name (`20261104-1532`, text part).

## 0.0.4 - 2026-11-05

1. Accept bounded UTF-8 assignment files without changing brackets or line endings.

## 0.0.3 - 2026-11-04

1. Document how to resolve `AMBIGUOUS_SESSION` inside the request string.

## 0.0.2 - 2026-11-04

1. Ship an owner-attested `config/default.json` that the launcher uses when `--config`
   is omitted: Claude Code (Opus 5.5 default, Fable 5.1, Sonnet 5.5) reviews, Codex
   (`gpt-6.1-sol` default, `gpt-6.1-terra`) reviews or executes, both at `medium` effort
   by default. An explicit `--config` replaces it.
2. Read Codex model and effort from the child's rollout `turn_context`, so a completed
   Codex session can resume (`model_basis: provider-rollout`).
3. Keep `CONSULTATION_REQUIRED`/`USER_INPUT_REQUIRED` with a malformed `handoff` as the
   child's status plus `handoff_invalid: true` instead of `FAILED`; the brief shows an
   exact `handoff` JSON example.
4. Accept a child result wrapped in one fenced code block (with or without a `json` tag,
   prose around the block is discarded) and report an unparseable result as `child result
   is not JSON v1: <first 80 characters>`; the child brief now asks for raw JSON (request
   `20261103-2343`).
5. Add a Claude Code execution profile for delegated orchestrators (`orchestrate` host
   action, project settings, workspace tools and subagents, no MCP or web tools); host
   JSON `pass_env` keeps named variables in the child; limit tools with `--tools` as
   well as `--allowedTools`.
6. Make Claude Code sessions resumable with the real `claude -p` envelope, record
   `model_basis` in the observed identity and measure resume rounds without an effort
   Claude never reports.
7. Add `--adopt-cli-session <uuid>` to bind an existing provider session to the registry,
   with refusal of a second owner, another canonical issue or a Claude Code session
   missing from the workspace's project.
8. Add a read-only `--status`: sessions of the repository with state, PID, elapsed time,
   the last message and tool call, and an `estimate` of tokens and cost per Claude Code
   session; a fresh Claude Code run records its `--session-id` before it starts.
9. Tell orchestrators to ask the owner through `USER_INPUT_REQUIRED` with a handoff, and
   give `BLOCKED` results the first output line as their reason.
10. Document the Codex execution host policy and sandbox limits (`workspace-write`, no
    network, no `.git` writes), a "Prepare" rule that routes such tasks to a Claude Code
    executor, journaling of session IDs, the outer-flag form of `--session`, `--task` and
    `--new`, and a minimal working host JSON example in `protocol.md`.

## 0.0.1 - 2026-11-01

1. Extract generic delegation from the unpublished embedded workflow prototype.
2. Separate domain context, result validation and intake through owner protocol v1;
   preserve opaque trusted owner context/selectors and typed prepare stops before state/model.
3. Preserve task/provider identity and nested-delegation checks; add installed resources.

4. Add independent fake-only CI and one canonical private-environment test entrypoint;
   document and test registry identity across installation-root relocation.
