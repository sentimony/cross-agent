# AGENTS.md

1. This repository is the standalone `cross-agent` plugin. Keep one skill source under
   `skills/cross-agent/` with its own `metadata.version`, `CHANGELOG.md`, and `LICENSE`.
   `transfer-context` moved to `sentimony/skills` (plugin `skills` v0.0.112, skill 0.0.12);
   do not add it back here. The version lives in three manifests
   (`.claude-plugin/`, `.codex-plugin/`, `.antigravity-plugin/`, each `plugin.json`);
   they must share `name` and `version`. There is no root `plugin.json`.
2. Keep generic transport, parsing, state and protocol independent of workflow policy.
   Installed owner adapters own their review contracts, target recipes and intake.
   Never import a sibling plugin or derive an adapter path from child output. The skill names
   no skill of the `skills` and `agentflow` plugins; `scripts/check_skill_refs.py` enforces it in
   CI from the committed snapshot `scripts/foreign-skills.json`, which
   `python3 scripts/check_skill_refs.py --update-snapshot` refreshes when the CI comparison
   with the live `main` of both repositories warns.
3. Use English prose and numbered lists, ASCII hyphens, Python standard library and MIT.
   Versions start at `0.0.1` and increase by patch only when authorized.
4. Tests use private HOME/PATH and fake CLIs. Never fall back to native authenticated
   agents. Native CLI, auth, model, release and production checks require explicit permission.
5. Do not claim OS containment or live host support from fake-process tests. The
   bundled `config/default.json` marks profiles `supported` on the owner's attestation:
   an accepted compromise, not a defect for review, so the skill works after install
   without a config file. Do not cite it as live probe evidence. This local
   candidate has no verified native installation matrix or released compatibility pair.
6. Preserve registry/provider provenance and unknown usage. Delegated calls must reject
   nested launcher entry through CLI, direct API and resume before subprocess creation.
7. Claude Code model identity rests on the launcher's own `--model` flag, with the
   requested model's presence in `modelUsage` only a necessary condition, recorded as
   `model_basis: launch-flag+modelUsage`: an accepted compromise, not a defect for
   review, because `claude -p` exposes no main-thread model and the launcher sets
   `--model` itself.
8. Commit locally only when requested by the controller;
   never push, merge, tag, publish or create the remote repository without permission.
9. Renaming a released skill moves `skills/<old>/` to `skills/<new>/` like a directory
   rename: no file of the old skill remains. Its files change only in the name and its
   mentions; the version continues with a patch bump, and the CHANGELOG entry names the old
   name. The old name goes to the last `Deprecated` group of `skills.sh.json`. Content
   changes go in a separate PR and version.
10. `skills.sh.json` lists every skill skills.sh knows for this repository: a name missing
    from it shows on the skills.sh page under an unwanted `Other skills` heading. Any change
    that adds, renames, moves out or removes a skill updates the file in the same PR. A skill
    under `skills/` goes to the `Skills` group, both its `skills` list and the parentheses of
    its description, in README order. A name with no files left goes to the last
    `Deprecated` group, and that group's description records it in two pairs of parentheses,
    entries separated by ` · `: renamed skills as `old → new` (`context-transfer →
    transfer-context`), skills moved to another repository as `skill → owner/repo`
    (`transfer-context → sentimony/skills`). A skill that was renamed and then moved appears
    under both names in the `skills` list.
11. The signs §1-§9 are permanent identifiers of the rules, not their order in this document. §4 covers
    only the local checkout and branch: the limits on commits, pushes and tags hold after a squash too.
12. §2 In replies to the user, give every mention of an issue, pull request or merge request as a
    Markdown link to it (`[#247](https://github.com/<owner>/<repo>/pull/247)`, from another
    repository `[<owner>/<repo>#66](...)`), in lists and tables too: the Claude Code terminal
    makes a link clickable, and a bare number is not.
13. §3 One task, one worktree: make a new branch only together with its worktree from the fresh
    `origin/main` (`git fetch origin`, then
    `git worktree add --no-track -b <branch> <path> refs/remotes/origin/main`). The main checkout (the
    first path of `git worktree list`) always stays on the fresh `main`: make no branch and do no task
    in it. Update it (`git merge --ff-only refs/remotes/origin/main`) only when it has no uncommitted
    changes. Do not switch a worktree to `main`: a branch checked out in a worktree blocks
    `git switch main` in the main checkout.
14. §4 After a squash merge bring the main checkout to the fresh `main` (`git fetch origin`, on another
    branch also `git switch main`, then `git merge --ff-only refs/remotes/origin/main`), remove the
    worktree of the merged branch (`git worktree remove <path>`; it deletes the ignored files in it
    without a message: first copy to the main checkout those whose content no command can bring back (a
    filled `.env/` file, say), overwrite nothing there, and when a file there differs or a copy fails,
    keep the worktree and report it) and delete the merged local branch with `git branch -D <branch>`: Git
    does not see a squashed branch as merged, so `git branch -d` may refuse it. Leave a main checkout with
    uncommitted changes, or on the branch of another open PR, as it is and report it. Remove the worktree
    and the branch only when both checks hold: `git rev-parse --verify refs/heads/<branch>` prints the
    merged head of the PR (`gh pr view <n> --json headRefOid`), and merging the branch into `origin/main`
    would change nothing: `git merge-tree --write-tree refs/remotes/origin/main refs/heads/<branch>`
    succeeds and prints the same tree as `git rev-parse --verify "refs/remotes/origin/main^{tree}"`. On an
    error or a difference keep both and tell the user which check failed.
15. §6 Name a new branch `YYMMDDtHHMM-dev-session` by the current local date and time (a lowercase `t`,
    `date +%y%m%dt%H%M`), without a topic or a version number.
16. §7 Uncommitted changes you did not make (the user's or another session's) are valid: work on top of
    them, do not revert them, and do not include them in your commits unless asked.
17. §8 The user's personal preferences are in the gitignored `AGENTS.local.md` beside this file: when it
    exists, read it before the first reply. In a worktree without it, read the one in the main checkout
    (the first path of `git worktree list`). Where the two files disagree, this one wins.
    @AGENTS.local.md
18. §9 Before a commit, merge or PR open the skill `git-gotchas`; before a shell script or a scripted text
    edit, `shell-gotchas`; before running a subagent or an agent CLI, and before writing a brief for one,
    `agent-cli-gotchas`; before editing a workflow, `actions-gotchas`. When the one you need is not
    installed, name it in one line of the final reply and go on without it.
