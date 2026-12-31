# Request and agent configuration

`cross_agent_request.py` contains pure functions. It reads only explicitly supplied
configuration paths and creates no subprocesses or files. CLI installation and PATH
presence grant no permission to use an agent.

## Host MCP requirement

The trusted host JSON may set boolean `require_mcp_isolation`, default `false`.
`true` returns `UNAVAILABLE` before starting any agent CLI: no adapter has verified MCP
isolation. A malformed value also refuses launch. A stored host's requirement remains in
force when an explicit host JSON is supplied for the same resolved workspace path. Other worktrees and subdirectories have
separate host state. The requirement gates agent CLI launch. Trusted owner
adapters can still prepare the assignment before preflight. Assignment text cannot
change this policy. Refreshing the host with `init-host --force` preserves this field.
Repair malformed host JSON before refreshing it. Adopting an external session binds
its host requirement without starting an agent. Successful re-adoption of the same binding can tighten that requirement,
and a later host with the flag off cannot relax it. The registry lock orders
re-adoption and reservation. Tightening applies to subsequent reservations and
does not cancel work already reserved. Fresh launches only create sessions
with the requirement off because required isolation is unavailable. This is separate from the `no-network` profile's host policy.

## Request syntax

Both forms normalize to the same request:

```text
claude opus low [example-skill --auto]
[example-skill --auto] claude opus low
```

Supply exactly one outer bracket pair. Nested brackets and backslash-escaped brackets
remain unchanged inside `assignment`, including leading/trailing whitespace. The
scanner counts brackets before tokenizing outer arguments; quotation marks inside
an assignment are ordinary data. Escape a literal unmatched bracket with a backslash.
Outer tokens use `shlex.split` with no shell execution or variable expansion.

The optional host JSON field `required_roots` is a list of absolute directory paths that
the task must read. The launcher returns `UNAVAILABLE` with the reason
`read-only profile cannot read: <root>` before starting a Claude Code read-only process
when a root lies outside `workspace`. This is a conservative launcher rule: the CLI's
actual read boundary is not verified (see [cli-runtime.md](cli-runtime.md)). Any other
value is rejected as `BLOCKED`. Omit the field for no check.

For arbitrary UTF-8 text, use the launcher option `--assignment-file <path>` and
supply selectors and outer flags in the request string, for example:

```sh
python3 <skill-dir>/scripts/cross_agent.py --host-context <host-json> \
  --assignment-file /path/to/brief.txt 'claude opus low --task new'
```

The file must be a regular file of at most 1 MiB (1,048,576 bytes). Choose its path from
the trusted user or host, and check its contents for secrets before sending them to an
agent CLI. Strict UTF-8 decoding preserves line endings, brackets, backslashes, and
whitespace; unmatched brackets need no escaping. A missing, empty, whitespace-only,
NUL-containing, or invalid UTF-8 file is rejected before launch or registry changes.
A bracket assignment and a file together are ambiguous and rejected; a request without
either assignment is also rejected. Role and profile still come from the trusted host
context.

When the host classifies the assignment as `skill` (its `assignment_kind`, not the
request form, decides this), the first word of the assignment is the installed skill name
and the rest is its arguments, whether the assignment came from the brackets or from
`--assignment-file`. A free-text brief without that name is read as a skill name and
returns `UNAVAILABLE: Explicit skill unavailable`; the reason says that the first word of
the assignment is read as the name of an installed skill and lists the installed skill names. Request parse errors end with the expected form,
`use '<agent> <model> <effort> [<skill> <brief>]'`.

Each agent group is `<family> [model] [effort]`. Canonical families are `codex`,
`claude-code`, and `antigravity`; input aliases `claude`, `gemini`, and `agy` remain
available. Existing model aliases (`opus`, `sonnet`, `haiku`, `fable`, `sol`, `terra`,
`astra`, `luna`, `lune`, `argon`, `flash`) expand before checking configured full model IDs.
An optional leading `cross-agent` or `/cross-agent` is accepted.

The outer flags are `--task <id|new>`, `--session <id>`, and `--new`. Duplicate flags
and unknown flags fail. `--session` conflicts with `--new` and `--task new`.
The outer flags may be written inside the request string, as in
`'--session <registry-id> claude sonnet medium [assignment]'`.
The `<registry-id>` is the `session_id` from `--status` or a result, not the provider's
`cli_session_id`.
`--auto` inside the assignment belongs to that assignment; outer `--auto` fails.
Classification of consultation, review, or execution comes from trusted host context.
Assignment text cannot select its own role or raise permissions.
The main order is `<agent> [model] [effort] [assignment]`; the assignment-first order stays
accepted. The launcher options `--task`, `--session` and `--new` may also be given as
separate arguments (`run` appends them to the request); a flag given in both places is a
duplicate-flag error.

## Schema version 1

Supply a mapping or a UTF-8 JSON path. This example describes a pending adapter;
resolving it returns `UNAVAILABLE` until the required adapter probe is verified.

```json
{
  "schema_version": 1,
  "agents": {
    "codex": {
      "models": {"gpt-6.1-sol": ["low", "medium"]},
      "default_model": "gpt-6.1-sol",
      "default_effort": "low",
      "profiles": ["read-only"],
      "capabilities": {"read-only": "requires-live-probe"}
    }
  }
}
```

All displayed fields are required. Additional fields, duplicate JSON keys, aliases
as configuration keys, malformed defaults, unsupported effort levels, or conflicting
role/profile combinations fail closed. `agents: {}` explicitly authorizes no agents.
The schema version must be integer `1`; booleans are rejected.

`models` maps each allowed full model ID to its nonempty list of verified effort
levels. Accepted effort names are `low`, `medium`, `high`, `xhigh`, and `max`; each
model can authorize a subset. Model IDs must come from the adapter's verified list,
provided by the trusted configuration owner. No model list is inferred from PATH
or an arbitrary assignment. Unknown models and efforts fail without substitution.

Optional `subagent_models` lists full model IDs that a running session may use as its own
subagents. They need not appear in `models`; a model only listed there cannot be launched
(`model <id> is allowed only as a subagent and cannot be launched`). A later layer may only
narrow the list. The launcher passes the union over the configured agents to the child in
its brief.

`profiles` lists `read-only`, `no-network` and/or `full`; the 0.0.7 spelling `execution`
is read as `no-network`, and listing both spellings is an error. A config written for
0.0.7 has no `full`, so a default run returns
`UNAVAILABLE: profile requires verified adapter support: full` until `full` is added to
`profiles` and `capabilities`. `capabilities` has exactly those keys,
each with `supported`, `requires-live-probe`, or `unavailable`. These statuses record
adapter evidence under [CLI runtime](cli-runtime.md); changing a status requires that
evidence. Every profile currently marked pending in that matrix must stay pending
until its live probe succeeds. Configuration parsing validates the status contract;
it does not perform the probe. Antigravity `no-network` and `full` remain unavailable even if a
configuration incorrectly marks them supported.

## Bundled default

The launcher reads `config/default.json` from the installed skill when `--config` is
omitted. It is an owner-attested default, not live probe evidence:

1. `claude-code`: `claude-opus-5-5` (default) and `claude-sonnet-5-5`, efforts `low`,
   `medium`, `high`, default `medium`; subagents `claude-sonnet-5-5` and `claude-haiku-5-5`.
2. `codex`: `gpt-6.2-sol` (default), `gpt-6.1-sol` and `gpt-6.1-terra`, the same efforts;
   subagents `gpt-6.1-terra` and `gpt-6.1-lune`.
3. `antigravity`: `gemini-4-carbon` (default), `gemini-4-argon` and `gemini-3.8-flash`, the
   same efforts; subagent `gemini-3.8-flash`. Every profile is `requires-live-probe`, so the family is
   skipped when no agent is named and unavailable when requested.
4. Profiles `read-only`, `no-network` and `full` are `supported` for Claude Code and Codex on
   the owner's attestation. `no-network` needs a host `policy` (see
   [CLI runtime](cli-runtime.md)); `full` does not. `claude-fable-5-1`, `xhigh` and `max`
   are not in the default; an explicit `--config` may list them.

An explicit `--config` replaces the default entirely; it is not layered on top. The
`load_config` library function stays pure: it never reads the default itself. A host
that wants the default as a ceiling passes it as `user_config` and its own policy as a
narrowing layer.

To allow one model the default lacks, copy the bundled default to a private file, add the
model under its family's `models` with the efforts you verified, and pass that file as
`--config` on every dry run and run:

```text
cp <skill-dir>/config/default.json /path/to/agents.json
# in /path/to/agents.json, under agents.codex.models, add one line:
#   "gpt-6.3-sol": ["low", "medium", "high"],
python3 <skill-dir>/scripts/cross_agent.py run --dry-run --config /path/to/agents.json \
  --repo <repo> --assignment-file /path/to/brief.txt 'codex gpt-6.3-sol medium'
```

Keep the rest of the file as copied (defaults, `profiles`, `capabilities`,
`subagent_models`); a model missing from `models` is refused with
`unknown or unauthorized model/effort: <family> <model> <effort> ...`, which names where
to allow it (`config/default.json` or `--config`). Layered `--config` that only adds a
model is not offered.

## Explicit sources and restrictions

`load_config` accepts `user_config`, `project_config`, and `host_config`. Each is an
explicit mapping or path; omitted sources are skipped. No conventional path is
searched and no user configuration is created or changed. Missing explicitly named
paths raise the normal filesystem error.

Layers apply in order user, project, host. The first supplied layer establishes the
allowlist. Every later layer must supply a complete schema and may only narrow it:
omitted agents/models/profiles disappear, effort lists can shrink, and capability
statuses can move from supported to pending to unavailable. Attempts to add an agent,
model, effort, profile, or stronger capability fail. Defaults may change within the
remaining model/effort allowlist. An empty restrictive layer disables every agent.
With no layers, the allowlist is empty. A project policy therefore cannot widen the
user policy when both are supplied.

## Python interface

Import these objects from `scripts/cross_agent_request.py`:

| Interface | Fields or result |
| --- | --- |
| `parse_request(text: str, assignment_file_text: str = None) -> Request` | Exact assignment interior plus normalized selectors/groups |
| `Request` | `assignment: str`, `agent_groups: tuple[AgentGroup, ...]`, `task_selector: str or None`, `session_selector: str or None`, `new_session: bool` |
| `AgentGroup` | Canonical `family`, optional `model`, optional `effort` |
| `load_config(*, host_config=None, project_config=None, user_config=None, role, profile) -> AgentConfig` | Validates explicit sources and merges restrictive layers |
| `validate_config(document) -> Mapping[str, AgentPolicy]` | Validates one JSON-shaped document |
| `AgentConfig` | `agents: Mapping[str, AgentPolicy]`, trusted `role`, trusted `profile` |
| `AgentPolicy` | `models: Mapping[str, tuple[str, ...]]`, `default_model`, `default_effort`, `profiles: tuple[str, ...]`, `capabilities: Mapping[str, str]`, `subagent_models: tuple[str, ...]` |
| `resolve_agents(request, config, host_family) -> list[AgentChoice]` | Authorized model/effort selections in request order |
| `AgentChoice` | `family`, `model`, `effort`, `role`, `profile`, `same_cli: bool` |
| `default_groups(config, host_family) -> tuple[AgentGroup, ...]` | Other configured families whose capability for the trusted profile is `supported` |

All dataclasses are frozen; contained mappings are trusted host-owned values. Build
configuration with `load_config` rather than constructing policies from unvalidated
external input. Role must be `consultation`, `review`, or `execution`; the first two
require `read-only`, and execution requires `no-network` or `full`.

`resolve_agents` uses `default_groups` (the other configured families whose capability for
the profile is `supported`, in sorted canonical order) when no groups are given. It requires exactly one execution recipient, including default
selection. Multiple read-only recipients remain separate choices. An explicit same
family is allowed and marked `same_cli`; session independence is checked by the state
layer. The resolver never selects a replacement model or filters a requested failing
recipient out of the result silently.

Syntax and authorization conflicts raise `ValueError`. Missing agents or unsupported
profiles raise `UnavailableError`, a `ValueError` subclass with `status = "UNAVAILABLE"`.
Callers should catch that subclass first. These functions do not validate task/session
existence, create registries, infer issue identity, or attest actual model identity;
those checks belong to the state and adapter layers.
