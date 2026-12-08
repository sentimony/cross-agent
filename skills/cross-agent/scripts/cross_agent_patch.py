"""Validate a host-owned patch workspace and capture its final contents."""
from hashlib import sha256
import fcntl
import os
from pathlib import Path
import re
import subprocess
import tempfile


def _git(workspace, *args, index=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0', GIT_TERMINAL_PROMPT='0')
    if index is not None:
        env['GIT_INDEX_FILE'] = str(index)
    try:
        return subprocess.run(
            ['git', '-c', 'core.fsmonitor=false', '-C', str(workspace), *args],
            env=env, check=True, capture_output=True,
        ).stdout
    except OSError as exc:
        raise ValueError('could not start Git for patch capture: ' + args[0]) from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError('patch workspace Git check failed: %s (exit %s)'
                         % (args[0], exc.returncode)) from exc


def _check_workspace(workspace, base):
    if not isinstance(base, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', base):
        raise ValueError('patch base must be a full Git commit ID')
    root = os.fsencode(Path(workspace).resolve())
    if _git(workspace, 'rev-parse', '--show-toplevel') != root + b'\n':
        raise ValueError('patch workspace must be the root of a linked Git worktree')
    git_dir = _git(workspace, 'rev-parse', '--absolute-git-dir')
    common_dir = _git(workspace, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if git_dir == common_dir:
        raise ValueError('patch workspace must be a linked Git worktree')
    if _git(workspace, 'rev-parse', 'HEAD') != base.encode('ascii') + b'\n':
        raise ValueError('patch workspace HEAD does not match the requested base')
    if _git(workspace, 'config', '--type=bool', '--default=false',
            '--get', 'core.sparseCheckout') == b'true\n':
        raise ValueError('patch workspace cannot use sparse checkout')
    tagged = _git(workspace, 'ls-files', '-v', '-z').split(b'\0')
    if any(entry.startswith(b'S ') or entry[:1].islower() for entry in tagged):
        raise ValueError('patch workspace cannot use skip-worktree or assume-unchanged')
    return Path(os.fsdecode(git_dir.removesuffix(b'\n')))


def validate_start(workspace, base, writable):
    if not writable:
        raise ValueError('patch capture requires an execution profile')
    git_dir = _check_workspace(workspace, base)
    if _git(workspace, 'status', '--porcelain=v1', '-z', '--untracked-files=all',
            '--ignore-submodules=none'):
        raise ValueError('patch workspace must start clean')
    return git_dir


def reserve(workspace, base):
    git_dir = validate_start(workspace, base, True)
    lock = os.open(git_dir / 'cross-agent-patch.lock',
                   os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('patch workspace already has an active capture run') from exc
        validate_start(workspace, base, True)
    except BaseException:
        os.close(lock)
        raise
    return lock


def capture(workspace, base, run_dir):
    _check_workspace(workspace, base)
    status = _git(workspace, 'status', '--porcelain=v2', '-z', '--no-renames', '--untracked-files=all',
                  '--ignore-submodules=none')
    for record in status.split(b'\0'):
        if record.startswith((b'1 ', b'2 ', b'u ')) and record.split(b' ', 4)[2].startswith(b'S'):
            raise ValueError('patch capture does not include submodule changes')
    # Stage the worktree contents in a private index to include new and deleted paths
    # while leaving the worktree index, staging choices and refs as the agent left them.
    with tempfile.TemporaryDirectory(prefix='patch-index-', dir=run_dir) as scratch:
        index = Path(scratch) / 'index'
        _git(workspace, 'read-tree', base, index=index)
        _git(workspace, 'add', '--all', index=index)
        summary = _git(workspace, 'diff', '--cached', '--raw', '-z', '--no-renames', '--no-color',
                       base, '--', index=index)
        for record in summary.split(b'\0')[::2]:
            if b'160000' in record.lstrip(b':').split(b' ', 2)[:2]:
                raise ValueError('patch capture does not include nested Git repositories')
        patch = _git(workspace, 'diff', '--cached', '--binary', '--full-index',
                     '--no-ext-diff', '--no-textconv', '--no-renames', '--no-relative', '--no-color',
                     '--src-prefix=a/', '--dst-prefix=b/', '--submodule=short',
                     base, '--', index=index)
    return patch, {'base': base, 'sha256': sha256(patch).hexdigest()}
