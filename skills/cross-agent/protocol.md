# Cross Agent protocol v1

1. Protocol and owner contract versions are integer `1`. Generic result statuses are
   `COMPLETED`, `CONSULTATION_REQUIRED`, `USER_INPUT_REQUIRED`, `BLOCKED`, `FAILED`,
   `UNAVAILABLE`, `CANCELLED`. Unknown provider identity and usage remain explicit.
2. Host JSON contains `task_context` (`registry_path`, `repo`, `conversation_id`,
   optional active task IDs/canonical issue), `host_family`, `workspace`,
   `artifact_root`, `target_identity`, trusted `assignment_kind`, `installed_skills`,
   `role`, optional `profile` (the host's ceiling: `read-only`, `no-network`, `full` or the
   legacy `execution`; default `full` for `role: execution`, `read-only` otherwise),
   optional timeout/policy/environment/`pass_env` (variable names kept
   in the child), answer and opaque `owner_context` object. CLI configuration is a
   separate explicit schema1 file; child text cannot supply host fields. Hosts should put
   `registry_path` and `artifact_root` under
   `~/.sentimony/cross-agent/cross-agent/<project>/`, not into an OS temporary directory,
   which a reboot clears; nothing then lands in the project tree. The launcher does not
   choose these paths, but it adds `registry_path under a temporary directory: <path>` or
   `artifact_root under a temporary directory: <path>` to the `warnings` list of the
   dispatch result when one of them is under `/tmp`, `/private/tmp`, `/var/tmp` or the
   system temporary directory; the status does not change. Both are directories:
   `registry_path` holds `registry.json` and `registry.lock`, and `artifact_root` holds
   one folder per run. Create both with `mkdir -m 700` (the parents must already exist),
   for example `mkdir -m 700 <registry_path>`. The launcher answers
   `UNSAFE_REGISTRY_PATH: <label> <path> mode <mode>, expected 700` (or `600` for
   `registry.json` and `registry.lock`) for a registry directory or file that group or
   others can access: run `chmod 700 <dir>` for the directory, `chmod 600 <file>` for a
   file. For `owner uid <n>, expected uid <m>` chmod does not help: the path must belong
   to the current user, so fix its ownership or choose another registry root. The
   launcher also answers `unsafe run root (mode 755, expected 700)` for an
   `artifact_root` whose mode is not exactly 700. Keep the parent directories under
   `~/.sentimony` closed to group and others too; the launcher does not check their mode.
   Minimal read-only consultation host JSON (`policy`, `answer` and `owner_context` are
   omitted; `host_family` is the host's own family, `claude-code` or `codex`):

   ```json
   {
     "task_context": {"registry_path": "<state>/registry", "repo": "<repo root>",
                      "conversation_id": "<host conversation id>"},
     "host_family": "claude-code",
     "workspace": "<repo root>",
     "artifact_root": "<state>/artifacts",
     "target_identity": {"tree": "<tree fingerprint>"},
     "role": "consultation",
     "profile": "read-only"
   }
   ```

   Add `assignment_kind: "skill"` and
   `installed_skills: {"<name>": {"origin": "<origin>", "base": "<absolute skill dir>"}}`
   to run an installed skill. The `no-network` profile also needs `policy` (`family`, `repo`,
   `fresh_evidence`, `resume_evidence`, `local_actions`, `delegation_blocked`,
   `config_isolated`; see [CLI runtime](cli-runtime.md)). When evidence is empty, the
   launcher answers
   `UNAVAILABLE: execution needs verified scoped host policy; missing_fields: ["fresh_evidence"]`
   (and `"resume_evidence"` for a resume). Both evidence fields are non-empty strings; a
   list or other type is named in `invalid_fields` (for example
   `fresh_evidence: expected non-empty string, got list`), not in `missing_fields`. A
   `policy` block for `no-network`:

   ```json
   "policy": {"family": "codex", "repo": "<absolute repo root>",
              "fresh_evidence": "<non-empty string>", "resume_evidence": "<non-empty string>",
              "local_actions": ["read", "write-workspace"],
              "delegation_blocked": true, "config_isolated": true}
   ```

   `family` and `repo` are strings, `local_actions` is a list of strings
   (`orchestrate` is also required for `claude-code`), the last two fields are booleans
   (`config_isolated` must be `true` for `codex`). `answer` carries the host's reply to a prior
   `USER_INPUT_REQUIRED` handoff.
3. Generic `DispatchResult` schema1 preserves task ID, target identity and recipient
   results. Each run records host session/run IDs, provider ID, actual model/effort,
   role/profile, operation, status, artifacts and usage. Registry schema1 remains
   compatible with the embedded checkpoint; installation paths do not define task or
   provider identity. A Codex run's `usage.json` also has `rate_limits`: the last rollout
   `token_count` event's snapshot taken after the run (`primary`, `secondary`,
   `plan_type`), or `null` when that event carries none, without data, and for other
   families. There is no snapshot before the run, so no delta or warning threshold.
   Each recipient result has `profile` (canonical name), `granted` (`write`, `network`,
   `git_write`, `mcp`, `basis`, and Claude Code `mcp_basis`; null for a family without an
   adapter). Codex `mcp` is `not_verified`; Claude Code `denied` has `mcp_basis` of
   `launcher_flags`, describing flags rather than observed isolation. `actions_observed`
   (always null: actions are not detected) and `subagents` (`observed`, `unexpected`; null
   when the adapter cannot see them). A Codex `no-network` recipient adds
   `codex no-network: sandbox workspace-write, no network, no write access to .git` to the
   dispatch `warnings`.
4. `integration_required` or an installed skill's equivalent flag requires `integration`.
   This binding contains stable `owner_id`, `adapter_id`, integer `contract_version: 1`,
   `protocol_version: 1`, and `capabilities: ["prepare", "validate", "intake"]`.
   The host separately allowlists `installed_root`, absolute `entrypoint` below that root,
   and an absolute trusted `interpreter`. No sibling discovery or response callback exists.
5. The launcher executes `[interpreter, entrypoint, "--stage", stage]` with JSON stdin.
   The request has `schema_version: 1`, `protocol_version: 1`, owner/adapter/contract/stage,
   host task kind/conversation/repo/role/operation/profile/target identity and domain `payload`.
   Once known, task/session/run/provider IDs are included for validation/intake.
   The reserved top-level `owner_context` is a JSON copy of trusted host input;
   only the installed owner interprets its domain keys, such as review records,
   current task ID, review path/intake identity or artifact root. Core does not infer them.
   Reserved `task_selection` contains the parsed `task_selector`, `session_selector`
   and `new_session`. Both fields remain outside domain payload and child output.
   Payload keys cannot overwrite host-owned fields.
6. Each response has exactly `schema_version`, `protocol_version`, `owner_id`, `adapter_id`,
   `contract_version`, `stage`, `payload`; metadata must match the trusted binding.
   Normal `prepare.payload` has `accepted: true` and a text `context`, plus an optional
   `brief_metrics` object (any other key is rejected; a non-object `brief_metrics` is rejected
   naming the field). Core stores `brief_metrics` on the run in the session state and shows it
   in `--status` (`null` when absent).
   An early stop instead has `accepted: false`, `status` equal to `USER_INPUT_REQUIRED`,
   `BLOCKED` or `UNAVAILABLE`, and a nonempty text `reason`; optional `handoff` is an
   object and `evidence` is a list. Extra/host-overriding fields are rejected.
   Typed stops return before any registry mutation or model launch.
   `validate.payload` and `intake.payload` each require `accepted: true`.
   Prepare receives assignment data; validate/intake receive `result` evidence.
7. Prepare runs before registry mutation/model launch. For successful domain results,
   validate and intake run before final `COMPLETED`; either rejection yields `FAILED` and
   retains raw artifacts. A transport failure is never upgraded by the owner adapter.
8. The installed owner owns domain policies, target freshness and intake ambiguity.
   Missing/incompatible binding or capability returns `UNAVAILABLE` before model/state.
   Follow-up generic consultation can use a compatible reviewer session without owner policy.
9. Adapter stderr/invalid response is a failure, not executable content. Native metadata,
   adapter authenticity and external service behavior require separate evidence.

## Subcommands

1. `run` prints the `DispatchResult`.
2. `run --dry-run` prints `{"schema_version": 1, "dry_run": true, "recipients": [...], "warnings": [...]}`.
   An available recipient carries `session`: `action` (`resume`, `new` or `blocked`), `reason`,
   `task` (the task id, or `new`), `session_id`, `cli_session_id` and `earlier_runs`, read
   from the registry without writing it. Recipients are decided in order on one in-memory
   copy, as a run decides them; a `blocked` session carries `action` and `reason`, and `detail` when the registry names the
   differing fields. A session the run would resume without a known provider session is
   `blocked` with `resume identity unavailable`, as the run itself refuses it.
3. `status` prints one line per session, or the rows below with `--json`.
   `show <file>` prints the status and answer text of each recipient of a saved `run` stdout
   or of a `result.json` (see "Result JSON" below).
4. `init-host` prints `{"schema_version": 1, "status": "COMPLETED", "host_context", "state_dir"}`.
5. `cancel` prints `{"schema_version": 1, "status": "COMPLETED", "action": "cancel", "session_id",
   "pid", "signalled": true}`, or `BLOCKED` with `UNKNOWN_SESSION`, `NOT_RUNNING` or `PID_MISMATCH`.
6. `wait` prints the status row with `waited_seconds` and `timed_out`; the exit code is 0
   (finished), 3 (timeout) or 2 (`BLOCKED`).

## Patch capture

1. Use one authorized execution recipient and a dedicated clean linked Git worktree,
   preferably detached. Pass its repository root as `--repo` and the full starting
   commit ID as `--patch-base`, or set `patch_base` in trusted host JSON. The normal
   profile rules still apply. Each capture starts a fresh task. Existing tracked
   changes, nonignored untracked files, sparse checkouts and hidden index entries
   block launch. A lock in the worktree's Git directory prevents a second capture
   run in the same worktree.
2. Ask the recipient to edit files and report its checks. It keeps `HEAD` at the base.
   On recipient completion the host captures final tracked changes, deletions and
   nonignored new files using a temporary index. It refuses submodule changes or
   embedded Git repositories. Git can write objects to the common object database
   and run the worktree's configured clean filters. Use trusted worktrees and Git
   configuration. Capture leaves the real index and refs untouched.
3. A completed result includes `artifacts.patch` (private `changes.patch`) and
   `patch: {"base": "<commit>", "sha256": "<digest>"}`. An empty patch is possible.
   Treat file contents and the recipient's test report as untrusted. Before sharing
   a patch, inspect it for secrets and check the digest. The calling host owns review,
   applying changes and cleaning up the worktree. An uncompleted result may retain
   evidence, including a captured patch if a later owner-adapter step fails.
4. If the recipient needs a decision, the capture stops with the handoff and leaves
   the edits in the worktree. The host can continue the normal session without
   patch capture, or start a fresh capture in another clean worktree once the brief
   includes the decision.

## Result JSON

Check for a top-level `status: BLOCKED` and `reason` before reading the results
array. The CLI exits with code 2 for this refusal, including host policy conflicts.
After dispatch starts, check each recipient's status and reason in `results`.
Session selection can block an individual recipient before its process starts.

`run` prints one `DispatchResult`; the answer text of a recipient is `results[i].output`,
there is no other place for it. One recipient (fields not needed to read the answer are
omitted):

```json
{"schema_version": 1, "task_id": "<task>", "target_identity": {"tree": "<tree>"},
 "warnings": [],
 "results": [
   {"family": "codex", "status": "COMPLETED", "output": "<the answer text>",
    "session_id": "<registry session>", "cli_session_id": "<provider session>",
    "actual_model": "<model>", "actual_effort": "<effort>",
    "profile": "read-only", "role": "consultation",
    "usage": {"tokens": {}, "cost_usd": null},
    "artifacts": {"result": "<run>/result.json", "output": "<run>/review.md",
                  "stdout": "<run>/stdout.json", "log": "<run>/run.log",
                  "brief": "<run>/brief.md", "identity": "<run>/identity.json",
                  "usage": "<run>/usage.json"}}]}
```

1. Several recipients give several entries in `results`, in request order; always iterate
   over `results`, also for one recipient.
2. `status` is one of the generic statuses. When the owner adapter refuses a completed
   report, the recipient is `FAILED` and adds `owner_stage` (`validate` or `intake`) and,
   when the adapter gave one, `owner_error` (its stderr or `reason`, with the values of secret-named environment variables and request fields masked, cut to
   500 characters, also appended to `run.log`); `output` keeps the reviewer's report.
   A recipient that did not finish has no
   `output` or a partial one and carries `reason`. `CONSULTATION_REQUIRED` and
   `USER_INPUT_REQUIRED` add `handoff` (`question`, `options`, `evidence`, `consultants`),
   or `handoff_invalid: true` with the question in `output`. A Codex recipient that answered
   `BLOCKED` or `UNAVAILABLE` without one tool call in its event stream adds `no_work: true`;
   the field is absent otherwise, also when the stream holds no items or an item type the
   launcher does not know.
3. `session_id` (registry) and `cli_session_id` (provider) are what a later resume needs;
   `cli_session_id` is `"unknown"` until the provider confirms it. Artifact paths are
   under `artifacts`; `artifacts.result` is the same entry as one `result.json`.
4. A run that stops before it starts a child (for example `BLOCKED`) prints a single
   document `{"schema_version": 1, "status": "BLOCKED", "reason": ...}` with no `results`.
   Text that is not JSON in the saved file is a launcher crash, not a result.
5. Read the answer with `python3 <skill-dir>/scripts/cross_agent.py show <file>`: one header
   line `[n/total] STATUS family model effort session=<id>` per recipient (with ` no_work` at
   the end when the result has it), then its
   `output` (its `reason` when there is no output). Exit code 0 when every recipient is
   `COMPLETED`, 1 when one is not, 2 (`BLOCKED` JSON) when the file is missing, is not JSON or
   is not a run result (a `results` list, or a `result.json` with `artifacts`).

## Status rows

`--status` prints `{"schema_version": 1, "sessions": [...]}` without writing the registry:
one row per session of the repository, newest run first. Each row has these fields; a
field that does not apply is `null`.

| Field | Meaning |
| --- | --- |
| `session_id` | Registry session ID. |
| `task` | Canonical issue, else the task ID. |
| `family`, `model`, `effort` | The session's agent identity. |
| `cli_session_id` | Provider session ID, bound or observed. |
| `launch_cli_session_id` | ID the launcher gave a running fresh Claude Code run. |
| `state` | Session state: `idle`, `running`, `completed`, `failed` or `blocked`. |
| `label` | The latest run's `--label` text. |
| `pid`, `alive` | Latest run's launcher PID; `alive` is checked only while the run is `running`. |
| `started_at`, `elapsed_seconds` | Start time and duration (until `finished_at` once finished). |
| `last_text`, `last_tool`, `last_at` | Last main-thread message, tool call and time (Claude Code). |
| `estimate` | Token and cost estimate from the transcripts (Claude Code), not billing data. |
| `result_path` | `result.json` of the latest run, or null. |
