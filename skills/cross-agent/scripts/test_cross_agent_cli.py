import contextlib
import fcntl
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import cross_agent_cli as cli
from cross_agent import HostContext
from cross_agent_request import AgentChoice, Request, load_config
from cross_agent_state import TaskContext, finish_session, reserve_session, select_session

SCRIPT = str(Path(__file__).with_name('cross_agent.py'))
GIT = '/usr/bin/git'
FAKE_CODEX = r'''#!/usr/bin/env python3
import json, subprocess, sys, time, uuid
from pathlib import Path
brief = sys.stdin.read()
args = sys.argv[1:]
if 'SLEEP' in brief:
    time.sleep(30)
if 'WRITE_PATCH_FIXTURE' in brief:
    Path('tracked.txt').write_text(Path.cwd().name + '\n')
    Path('remove.txt').unlink()
    Path('new.bin').write_bytes(b'\x00\x01')
    Path('ignored.txt').write_text('not in the patch')
if 'MOVE_PATCH_HEAD' in brief:
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                    'commit', '--allow-empty', '-m', 'different HEAD'],
                   check=True, capture_output=True)
if 'CREATE_EMBEDDED_REPO' in brief:
    subprocess.run(['git', 'init', 'embedded'], check=True, capture_output=True)
    subprocess.run(['git', '-C', 'embedded', '-c', 'user.name=t',
                    '-c', 'user.email=t@example.invalid', 'commit', '--allow-empty',
                    '-m', 'nested HEAD'], check=True, capture_output=True)
if 'DIRTY_SUBMODULE' in brief:
    Path('submodule/new.txt').write_text('not part of the outer patch')
sid = str(uuid.uuid4())
if 'resume' in args and 'RESUME_FIXTURE' in brief:
    sid = next(arg for arg in args if len(arg) == 36 and arg.count('-') == 4)
    assert str(uuid.UUID(sid)) == sid
print(json.dumps({'type': 'thread.started', 'thread_id': sid}), flush=True)
print(json.dumps({'type': 'session_meta', 'payload': {'model': 'gpt-6.2-sol', 'reasoning_effort': 'low'}}), flush=True)
answer = {'schema_version': 1, 'status': 'COMPLETED', 'output': ' '.join(args)}
if 'PATCH_HANDOFF' in brief:
    Path('partial.txt').write_text('partial changes')
    answer.update(status='USER_INPUT_REQUIRED', handoff={
        'question': 'Continue?', 'options': ['Yes'], 'evidence': [], 'consultants': []})
Path(args[args.index('-o') + 1]).write_text(json.dumps(answer))
'''


class CliFixture(unittest.TestCase):
    def setUp(self):
        if not os.path.exists(GIT):
            self.skipTest('git is required for the repository fixture')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir(mode=0o700)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        (self.bin / 'python3').symlink_to(sys.executable)
        (self.bin / 'git').symlink_to(GIT)
        (self.bin / 'codex').write_text(FAKE_CODEX)
        (self.bin / 'codex').chmod(0o700)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        for args in (['init'], ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                'commit', '--allow-empty', '-m', 'initial']):
            subprocess.run([GIT, '-C', str(self.repo), *args], check=True, capture_output=True)
        (self.root / 'brief.txt').write_text('question')
        self.env = {'PATH': str(self.bin), 'HOME': str(self.home), 'CLAUDE_CODE_SESSION_ID': 'conv-1',
                    'LANG': 'C'}

    def run_cli(self, *args, env=None, input=None):
        result = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                                env=self.env if env is None else env, input=input, cwd=str(self.repo))
        try:
            document = json.loads(result.stdout) if result.stdout.strip().startswith(('{', '[')) else None
        except ValueError:
            document = None
        return result, document

    def state(self):
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            return cli.state_dir(self.repo)

    def brief(self):
        return ['--assignment-file', str(self.root / 'brief.txt')]


class RunTests(CliFixture):
    def test_mcp_grants_on_fresh_and_resumed_fake_cli_matrix(self):
        claude = self.bin / 'claude'
        claude.write_text('''#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
sys.stdin.read()
sid = args[args.index('--session-id') + 1] if '--session-id' in args else args[args.index('--resume') + 1]
print(json.dumps({'type': 'result', 'is_error': False, 'session_id': sid,
                  'modelUsage': {'claude-opus-5-5': {}},
                  'result': json.dumps({'schema_version': 1, 'status': 'COMPLETED', 'output': 'done'})}))
''')
        claude.chmod(0o700)
        agy = self.bin / 'agy'
        agy.write_text('''#!/usr/bin/env python3
import json, sys
sys.stdin.read()
print(json.dumps({'status': 'SUCCESS', 'conversation_id': '11111111-2222-3333-4444-555555555555',
                  'response': json.dumps({'schema_version': 1, 'status': 'COMPLETED', 'output': 'done'})}))
''')
        agy.chmod(0o700)
        marker = self.root / 'cli-starts'
        for executable in (self.bin / 'codex', claude, agy):
            source = executable.read_text()
            shebang, body = source.split('\n', 1)
            executable.write_text(shebang + '\n' +
                                  'with open(%r, "a") as f: f.write("start\\n")\n' % str(marker) + body)
        (self.root / 'brief.txt').write_text('RESUME_FIXTURE')
        for family, model, profiles in (('codex', 'gpt-6.2-sol', ('read-only', 'no-network', 'full')),
                                        ('claude-code', 'claude-opus-5-5', ('read-only', 'no-network', 'full')),
                                        ('antigravity', 'gemini-4-argon', ('read-only',))):
            for profile in profiles:
                for explicit in (False, True):
                    with self.subTest(family=family, profile=profile, explicit=explicit):
                        state = self.state()
                        import shutil
                        if state.exists():
                            shutil.rmtree(state)
                        with patch.dict(os.environ, {'HOME': str(self.home)}):
                            cli.ensure_private_dirs(state)
                        with patch.dict(os.environ, {'HOME': str(self.home)}):
                            host = cli.host_document(self.repo, 'claude-code', 'matrix')
                        host.update(role='consultation' if profile == 'read-only' else 'execution',
                                    profile=profile, require_mcp_isolation=False)
                        if profile == 'no-network':
                            host['policy'] = dict(family=family, repo=str(self.repo), fresh_evidence='fixture',
                                resume_evidence='fixture', local_actions=['read', 'write-workspace'] +
                                (['orchestrate'] if family == 'claude-code' else []),
                                delegation_blocked=True, config_isolated=family == 'codex')
                        path = self.root / 'matrix-host.json' if explicit else state / 'host.json'
                        path.write_text(json.dumps(host))
                        config = self.root / 'matrix-config.json'
                        config.write_text(json.dumps({'schema_version': 1, 'agents': {family: {
                            'models': {model: ['low']}, 'default_model': model, 'default_effort': 'low',
                            'profiles': list(profiles), 'capabilities': {p: 'supported' for p in profiles}}}}))
                        host_args = ['--host-context', str(path)] if explicit else ['--repo', str(self.repo)]
                        args = [*host_args, '--config', str(config), *self.brief(), f'{family} {model} low']
                        result, doc = self.run_cli('run', *args)
                        entry = doc['results'][0]
                        self.assertEqual(entry['status'], 'COMPLETED', result.stdout + result.stderr)
                        expected = None if family == 'antigravity' else ('not_verified' if family == 'codex' else 'denied')
                        self.assertEqual(None if entry['granted'] is None else entry['granted']['mcp'], expected)
                        host['require_mcp_isolation'] = True
                        path.write_text(json.dumps(host))
                        starts = marker.read_text()
                        for continuation in ([], ['--session', entry['session_id']]):
                            result, doc = self.run_cli('run', *continuation, *args)
                            self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE', result.stdout)
                            self.assertIn('MCP isolation', doc['results'][0]['reason'])
                            self.assertEqual(marker.read_text(), starts)
                        host['require_mcp_isolation'] = False
                        path.write_text(json.dumps(host))
                        result, doc = self.run_cli('run', '--session', entry['session_id'], *args)
                        follow = doc['results'][0]
                        self.assertEqual(follow['status'], 'UNAVAILABLE' if family == 'antigravity' else 'COMPLETED', result.stdout)
                        self.assertEqual(None if follow['granted'] is None else follow['granted']['mcp'], expected)

    def test_mcp_requirement_blocks_stored_and_explicit_hosts(self):
        for explicit in (False, True):
            for requirement in (True, 'true', None, 1):
                with self.subTest(explicit=explicit, requirement=requirement):
                    host = cli.host_document(self.repo, 'claude-code', 'mcp-test')
                    host['require_mcp_isolation'] = requirement
                    path = self.root / 'mcp-host.json' if explicit else self.state() / 'host.json'
                    if not explicit:
                        with patch.dict(os.environ, {'HOME': str(self.home)}):
                            cli.ensure_private_dirs(path.parent)
                    path.write_text(json.dumps(host))
                    args = ['--host-context', str(path)] if explicit else ['--repo', str(self.repo)]
                    result, doc = self.run_cli('run', *args, *self.brief(), 'codex sol low')
                    self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE', result.stdout)
                    self.assertIn('MCP isolation', doc['results'][0]['reason'])
                    preview, data = self.run_cli('run', *args, '--dry-run', *self.brief(), 'codex sol low')
                    self.assertFalse(data['recipients'][0]['available'], preview.stdout)
                    path.unlink()

    def test_explicit_host_cannot_weaken_saved_mcp_requirement(self):
        saved = cli.host_document(self.repo, 'claude-code', 'mcp-test')
        saved['require_mcp_isolation'] = True
        path = self.state() / 'host.json'
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            cli.ensure_private_dirs(path.parent)
        path.write_text(json.dumps(saved))
        supplied = dict(saved, require_mcp_isolation=False)
        explicit = self.root / 'explicit.json'
        explicit.write_text(json.dumps(supplied))
        result, doc = self.run_cli('run', '--host-context', str(explicit), *self.brief(), 'codex sol low')
        self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE', result.stdout)

    def test_resume_keeps_saved_session_mcp_requirement(self):
        provider = '00000000-0000-4000-8000-000000000001'
        result, doc = self.run_cli('init-host', '--repo', str(self.repo), '--host-family',
                                   'claude-code', '--conversation-id', 'adopt-test')
        path = Path(doc['host_context'])
        host = json.loads(path.read_text())
        path.write_text(json.dumps(dict(host, require_mcp_isolation=True)))
        adopt = ['adopt', '--mode', 'read-only', provider, 'codex sol low [work]']
        result, doc = self.run_cli(*adopt)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sid = doc['session_id']
        registry = self.state() / 'registry' / 'registry.json'
        path.write_text(json.dumps(host))
        _, repeated = self.run_cli(*adopt)
        self.assertEqual(repeated['session_id'], sid)
        (self.bin / 'codex').write_text('#!/usr/bin/env python3\nfrom pathlib import Path\nPath(%r).touch()\n' % str(self.root / 'launched'))
        args = ['--session', sid, '--kind', 'consultation', *self.brief(), 'codex sol low']
        result, doc = self.run_cli('run', *args)
        self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE', result.stdout)
        self.assertFalse((self.root / 'launched').exists())
        result, doc = self.run_cli('run', '--dry-run', *args)
        self.assertFalse(doc['recipients'][0]['available'], result.stdout)
        self.assertTrue(json.loads(registry.read_text())['sessions'][sid]['require_mcp_isolation'])

    def test_re_adoption_tightens_mcp_requirement(self):
        provider = '00000000-0000-4000-8000-000000000002'
        _, doc = self.run_cli('init-host', '--repo', str(self.repo), '--host-family',
                              'claude-code', '--conversation-id', 'tighten')
        path = Path(doc['host_context'])
        host = json.loads(path.read_text())
        adopt = ['adopt', '--mode', 'read-only', provider, 'codex sol low [work]']
        _, first = self.run_cli(*adopt)
        path.write_text(json.dumps(dict(host, require_mcp_isolation=True)))
        _, second = self.run_cli(*adopt)
        self.assertEqual(first['session_id'], second['session_id'])
        path.write_text(json.dumps(host))
        result, doc = self.run_cli('run', '--session', first['session_id'], '--kind',
                                   'consultation', *self.brief(), 'codex sol low')
        self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE', result.stdout)
        self.assertIn('MCP isolation', doc['results'][0]['reason'])

    def test_duplicate_mcp_requirement_is_refused(self):
        host = cli.host_document(self.repo, 'claude-code', 'mcp-test')
        path = self.root / 'duplicate.json'
        path.write_text(json.dumps(host)[:-1] + ', "require_mcp_isolation": true, "require_mcp_isolation": false}')
        result, doc = self.run_cli('run', '--host-context', str(path), *self.brief(), 'codex sol low')
        self.assertEqual(doc['status'], 'BLOCKED', result.stdout)
        self.assertIn('duplicate JSON field', doc['reason'])

    def git(self, repo, *args):
        return subprocess.check_output([GIT, '-C', str(repo), *args], env=self.env)

    def test_two_patch_runs_capture_separate_worktree_changes(self):
        (self.repo / 'tracked.txt').write_text('original\n')
        (self.repo / 'remove.txt').write_text('remove me\n')
        (self.repo / '.gitignore').write_text('ignored.txt\n')
        self.git(self.repo, 'add', '.')
        self.git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                 'commit', '-m', 'patch base')
        self.git(self.repo, 'config', 'color.diff', 'always')
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        (self.root / 'brief.txt').write_text('WRITE_PATCH_FIXTURE')
        main_index = (self.repo / '.git/index').read_bytes()
        main_refs = self.git(self.repo, 'for-each-ref')
        gathered = []

        for name in ('proposal-a', 'proposal-b'):
            worktree = self.root / name
            self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
            index = Path(self.git(worktree, 'rev-parse', '--path-format=absolute',
                                  '--git-path', 'index').decode().strip())
            prior_index = index.read_bytes()
            result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                       *self.brief(), 'codex sol low')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            entry = doc['results'][0]
            patch_file = Path(entry['artifacts']['patch'])
            patch = patch_file.read_bytes()
            self.assertEqual(entry['patch'], {'base': base, 'sha256': hashlib.sha256(patch).hexdigest()})
            self.assertEqual(index.read_bytes(), prior_index)
            self.assertEqual(patch_file.stat().st_mode & 0o777, 0o600)
            self.git(self.repo, 'apply', '--check', str(patch_file))
            self.assertIn(('+' + name).encode(), patch)
            self.assertIn(b'deleted file mode', patch)
            self.assertIn(b'GIT binary patch', patch)
            self.assertNotIn(b'ignored.txt', patch)
            self.assertNotIn(b'\x1b[', patch)
            gathered.append((entry['session_id'], patch))

        self.assertNotEqual(gathered[0][0], gathered[1][0])
        self.assertNotEqual(gathered[0][1], gathered[1][1])
        self.assertEqual((self.repo / '.git/index').read_bytes(), main_index)
        self.assertEqual(self.git(self.repo, 'for-each-ref'), main_refs)
        self.assertEqual(self.git(self.repo, 'status', '--porcelain'), b'')

    def test_patch_capture_refuses_unsafe_start(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        worktree = self.root / 'patch-worktree'
        self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
        cases = (
            (self.repo, base, (), 'linked Git worktree'),
            (worktree, base, ('--mode', 'read-only'), 'execution profile'),
            (worktree, '0' * len(base), (), 'HEAD does not match'),
            (worktree, base, ('--task', 'existing'), 'cannot resume a session'),
        )
        for workspace, commit, mode, reason in cases:
            with self.subTest(reason=reason):
                for preview in ((), ('--dry-run',)):
                    result, doc = self.run_cli('run', '--repo', str(workspace), '--patch-base',
                                               commit, *mode, *preview, *self.brief(), 'codex sol low')
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn(reason, doc['reason'])
        (worktree / 'existing-change.txt').write_text('unrelated\n')
        result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                   *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('must start clean', doc['reason'])

    def test_patch_capture_refuses_hidden_index_entries(self):
        (self.repo / 'tracked.txt').write_text('original\n')
        self.git(self.repo, 'add', '.')
        self.git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                 'commit', '-m', 'patch base')
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        worktree = self.root / 'patch-worktree'
        self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
        (worktree / 'tracked.txt').write_text('unrelated\n')
        result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                   *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('must start clean', doc['reason'])
        for flag in ('skip-worktree', 'assume-unchanged'):
            with self.subTest(flag=flag):
                self.git(worktree, 'update-index', '--' + flag, 'tracked.txt')
                result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                           *self.brief(), 'codex sol low')
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('skip-worktree or assume-unchanged', doc['reason'])
                self.git(worktree, 'update-index', '--no-' + flag, 'tracked.txt')
        self.git(worktree, 'config', 'core.sparseCheckout', 'true')
        result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                   *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('cannot use sparse checkout', doc['reason'])

    def test_capture_refuses_changed_head_and_embedded_repo(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        for marker, reason in (('MOVE_PATCH_HEAD', 'HEAD does not match'),
                               ('CREATE_EMBEDDED_REPO', 'nested Git repositories')):
            with self.subTest(marker=marker):
                worktree = self.root / marker
                self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
                (self.root / 'brief.txt').write_text(marker)
                result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                           *self.brief(), 'codex sol low')
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                entry = doc['results'][0]
                self.assertIn(reason, entry['reason'])
                self.assertNotIn('patch', entry['artifacts'])

    def test_patch_capture_lock_and_empty_result(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        worktree = self.root / 'patch-worktree'
        self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
        git_dir = Path(self.git(worktree, 'rev-parse', '--absolute-git-dir').decode().strip())
        args = ('run', '--repo', str(worktree), '--patch-base', base, *self.brief(), 'codex sol low')
        with (git_dir / 'cross-agent-patch.lock').open('wb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result, doc = self.run_cli(*args)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn('active capture run', doc['results'][0]['reason'])
        result, doc = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(Path(doc['results'][0]['artifacts']['patch']).read_bytes(), b'')

    def test_patch_capture_refuses_a_dirty_submodule(self):
        nested_base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        self.git(self.repo, 'update-index', '--add', '--cacheinfo',
                 '160000,' + nested_base + ',submodule')
        self.git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                 'commit', '-m', 'record submodule')
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        worktree = self.root / 'patch-worktree'
        self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
        self.git(worktree, 'clone', '--no-checkout', str(self.repo), 'submodule')
        self.git(worktree / 'submodule', 'checkout', '--detach', nested_base)
        (self.root / 'brief.txt').write_text('DIRTY_SUBMODULE')

        result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                   *self.brief(), 'codex sol low')

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('does not include submodule changes', doc['results'][0]['reason'])
        self.assertNotIn('patch', doc['results'][0]['artifacts'])

    def test_patch_handoff_returns_the_question_and_preserves_edits(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        worktree = self.root / 'patch-worktree'
        self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
        (self.root / 'brief.txt').write_text('PATCH_HANDOFF')

        result, doc = self.run_cli('run', '--repo', str(worktree), '--patch-base', base,
                                   *self.brief(), 'codex sol low')

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        entry = doc['results'][0]
        self.assertEqual(entry['status'], 'USER_INPUT_REQUIRED')
        self.assertEqual(entry['handoff']['question'], 'Continue?')
        self.assertNotIn('patch', entry['artifacts'])
        self.assertEqual((worktree / 'partial.txt').read_text(), 'partial changes')

    def test_run_defaults_to_full_and_builds_private_state(self):
        result, doc = self.run_cli('run', '--repo', str(self.repo), *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        entry = doc['results'][0]
        self.assertEqual((entry['profile'], entry['role']), ('full', 'execution'))
        self.assertIn('danger-full-access', entry['output'])
        self.assertEqual(entry['granted']['network'], 'allowed')
        self.assertEqual(oct(self.state().stat().st_mode & 0o777), '0o700')
        self.assertEqual(oct((self.state() / 'registry').stat().st_mode & 0o777), '0o700')

    def test_explicit_consultation_caps_saved_and_supplied_hosts(self):
        self.run_cli('init-host', '--repo', str(self.repo), '--host-family', 'claude-code',
                     '--conversation-id', 'conv-1')
        host = self.state() / 'host.json'
        raw = json.loads(host.read_text())
        raw.update(assignment_kind='consultation', profile='full')
        host.write_text(json.dumps(raw))
        for source in ([], ['--host-context', str(host)]):
            for flags, expected in (([], 'danger-full-access'),
                                    (['--kind', 'consultation'], '-s read-only'),
                                    (['--kind', 'consultation', '--mode', 'read-only'], '-s read-only')):
                result, doc = self.run_cli('run', *source, *flags, '--task', 'new',
                                           *self.brief(), 'codex sol low')
                self.assertEqual(result.returncode, 0, doc)
                self.assertIn(expected, doc['results'][0]['output'])
        raw.update(profile='no-network')
        host.write_text(json.dumps(raw))
        _, run = self.run_cli('run', '--kind', 'consultation', '--task', 'new',
                              *self.brief(), 'codex sol low')
        reader = run['results'][0]
        self.assertEqual(reader['role'], 'consultation')
        self.assertIn('-s read-only', reader['output'])
        raw.update(role='review', profile='read-only', assignment_kind='skill')
        host.write_text(json.dumps(raw))
        _, doc = self.run_cli('run', '--kind', 'consultation', '--task', 'new',
                              *self.brief(), 'codex sol low')
        self.assertEqual(doc['results'][0]['role'], 'review')
        self.assertIn('-s read-only', doc['results'][0]['output'])
        sid = doc['results'][0]['session_id']
        raw.update(role='execution', profile='full', assignment_kind='consultation')
        host.write_text(json.dumps(raw))
        result, doc = self.run_cli('run', '--session', sid, *self.brief(), 'codex sol low')
        self.assertIn('INCOMPATIBLE_SESSION', result.stdout)
        raw['task_context']['preserve_review_role'] = True
        host.write_text(json.dumps(raw))
        (self.root / 'brief.txt').write_text('RESUME_FIXTURE')
        result, doc = self.run_cli('run', '--session', sid, '--kind', 'consultation',
                                   *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, doc)
        self.assertEqual(doc['results'][0]['role'], 'review')
        self.assertIn('sandbox_mode="read-only"', doc['results'][0]['output'])

    def test_explicit_consultation_distinguishes_host_and_adapter_denials(self):
        config = self.root / 'config.json'
        args = ['--kind', 'consultation', '--config', str(config), *self.brief(), 'codex sol low']
        _, first = self.run_cli('run', '--kind', 'consultation', *self.brief(), 'codex sol low')
        sid = first['results'][0]['session_id']
        policy = dict(models={'gpt-6.2-sol': ['low']}, default_model='gpt-6.2-sol', default_effort='low')
        for profile, status, expected in (('full', 'supported', 'BLOCKED'),
                                          ('read-only', 'unavailable', 'UNAVAILABLE')):
            policy.update(profiles=[profile], capabilities={profile: status})
            config.write_text(json.dumps(dict(schema_version=1, agents={'codex': policy})))
            for selection in (args, args[:-1], ['--session', sid, *args[2:]]):
                result, doc = self.run_cli('run', *selection)
                self.assertEqual(result.returncode, 2 if expected == 'BLOCKED' else 1, doc)
                self.assertEqual(doc.get('results', [doc])[0]['status'], expected, doc)

    def test_explicit_consultation_refuses_writers_and_patch(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        args = ['--kind', 'consultation', *self.brief(), 'codex sol low']
        for preview in ([], ['--dry-run']):
            for flags in (['--mode', 'full'], ['--mode', 'no-network'], ['--patch-base', base]):
                result, doc = self.run_cli('run', *preview, *flags, *args)
                self.assertEqual(result.returncode, 2, doc)
                self.assertEqual(doc['status'], 'BLOCKED')
                self.assertIn('consultation', doc['reason'])
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            raw = cli.host_document(self.repo, 'claude-code', 'conv-1')
        raw['patch_base'] = base
        host = self.root / 'host.json'
        host.write_text(json.dumps(raw))
        _, doc = self.run_cli('run', '--host-context', str(host), *args)
        self.assertEqual(doc['status'], 'BLOCKED')
        self.assertIn('consultation', doc['reason'])
        self.assertFalse((self.state() / 'registry' / 'registry.json').exists())

    def test_corrupt_registry_blocks_named_resume_before_dispatch(self):
        args = [*self.brief(), 'codex sol low']
        _, run = self.run_cli('run', *args)
        sid = run['results'][0]['session_id']
        registry = self.state() / 'registry' / 'registry.json'
        registry.write_text('{')
        marker = self.root / 'dispatched'
        (self.bin / 'codex').write_text(
            '#!/usr/bin/env python3\nfrom pathlib import Path\nPath(__file__).resolve().parents[1].joinpath("dispatched").touch()\n')
        for flags in ([], ['--kind', 'consultation']):
            with self.subTest(flags=flags):
                result, doc = self.run_cli('run', '--session', sid, *flags, *args)
                self.assertEqual(result.returncode, 2, doc)
                self.assertEqual(doc['status'], 'BLOCKED')
                self.assertEqual(doc['reason'], 'INCOMPATIBLE_SESSION: CORRUPT_REGISTRY')
                self.assertNotIn('results', doc)
                self.assertFalse(marker.exists())
                self.assertEqual(registry.read_text(), '{')

    def test_explicit_consultation_resume_and_legacy_registry(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        (self.root / 'brief.txt').write_text('RESUME_FIXTURE')
        args = [*self.brief(), 'codex sol low']
        _, preview = self.run_cli('run', '--dry-run', '--kind', 'consultation', *args)
        self.assertEqual(preview['recipients'][0]['profile'], 'read-only')
        _, run = self.run_cli('run', '--kind', 'consultation', *args)
        sid = run['results'][0]['session_id']
        registry = self.state() / 'registry' / 'registry.json'
        def stored():
            return json.loads(registry.read_text())['sessions'][sid]
        self.assertIs(stored()['explicit_consultation'], True)
        original = registry.read_bytes()
        for flags in (['--mode', 'full'], ['--mode', 'no-network'], ['--patch-base', base],
                      ['--new']):
            _, doc = self.run_cli('run', '--session', sid, *flags, *args)
            self.assertEqual(doc['status'], 'BLOCKED')
            reason = 'session conflicts' if flags == ['--new'] else 'consultation'
            self.assertIn(reason, doc['reason'])
        _, doc = self.run_cli('run', '--dry-run', *self.brief(), 'codex sol low --session ' + sid)
        self.assertEqual(doc['recipients'][0]['session']['action'], 'resume')
        self.assertEqual(doc['recipients'][0]['profile'], 'read-only')
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            raw = cli.host_document(self.repo, 'claude-code', 'conv-1')
        context = self.root / 'host.json'
        for conflict in (dict(patch_base=base), dict(patch_base=base, assignment_kind='skill')):
            context.write_text(json.dumps(dict(raw, **conflict)))
            result, doc = self.run_cli('run', '--session', sid, '--host-context', str(context), *args)
            self.assertEqual(result.returncode, 2, doc)
            self.assertEqual(doc['status'], 'BLOCKED')
            self.assertIn('consultation', doc['reason'])
        self.assertEqual(registry.read_bytes(), original)
        for flags in ([], ['--kind', 'consultation']):
            result, doc = self.run_cli('run', '--session', sid, *flags, *args)
            self.assertEqual(result.returncode, 0, doc)
            self.assertIn('sandbox_mode="read-only"', doc['results'][0]['output'])
        for role, profile, preserve, allowed in (
                ('execution', 'no-network', False, True),
                ('review', 'read-only', False, False),
                ('execution', 'full', True, False)):
            raw['task_context']['preserve_review_role'] = preserve
            context.write_text(json.dumps(dict(raw, role=role, profile=profile)))
            result, doc = self.run_cli('run', '--session', sid, '--host-context', str(context),
                                       '--kind', 'consultation', *args)
            if allowed:
                self.assertEqual(result.returncode, 0, doc)
                self.assertIn('sandbox_mode="read-only"', doc['results'][0]['output'])
            else:
                self.assertIn('INCOMPATIBLE_SESSION', result.stdout)
        data = json.loads(registry.read_text())
        row = data['sessions'][sid]
        del row['explicit_consultation']
        registry.write_text(json.dumps(data))
        _, doc = self.run_cli('run', '--session', sid, '--kind', 'consultation', *args)
        self.assertEqual(doc['results'][0]['status'], 'COMPLETED')
        self.assertIs(stored()['explicit_consultation'], True)

    def test_explicit_consultation_preserves_host_callers_and_legacy_resume(self):
        (self.root / 'brief.txt').write_text('RESUME_FIXTURE')
        self.run_cli('init-host', '--repo', str(self.repo), '--host-family', 'claude-code',
                     '--conversation-id', 'conv-1')
        host = self.state() / 'host.json'
        raw = json.loads(host.read_text())
        raw.update(assignment_kind='consultation', policy=dict(
            family='codex', repo=str(self.repo), fresh_evidence='fixture', resume_evidence='fixture',
            local_actions=['read', 'write-workspace'], delegation_blocked=True, config_isolated=True))
        registry = self.state() / 'registry' / 'registry.json'
        args = [*self.brief(), 'codex sol low']
        for caller, role, profile, sandbox in (
                ('reverse-cross-review author', 'execution', 'full', 'danger-full-access'),
                ('reverse-cross-cr author', 'execution', 'full', 'danger-full-access'),
                ('limited author', 'execution', 'no-network', 'workspace-write'),
                ('legacy author', 'execution', 'execution', 'workspace-write'),
                ('cross-cr reviewer', 'review', 'read-only', 'read-only'),
                ('reverse-cross-review reviewer', 'review', 'read-only', 'read-only'),
                ('restricted host', 'consultation', 'read-only', 'read-only')):
            with self.subTest(caller=caller):
                raw.update(role=role, profile='no-network' if profile == 'execution' else profile)
                host.write_text(json.dumps(raw))
                flags = ['--mode', 'read-only'] if caller == 'cross-cr reviewer' else []
                result, doc = self.run_cli('run', '--task', 'new', *flags, *args)
                self.assertEqual(result.returncode, 0, doc)
                self.assertIn(sandbox, doc['results'][0]['output'])
                sid = doc['results'][0]['session_id']
                data = json.loads(registry.read_text())
                row = data['sessions'][sid]
                self.assertIs(row.pop('explicit_consultation'), False)
                row['profile'] = profile
                registry.write_text(json.dumps(data))
                result, doc = self.run_cli('run', '--session', sid, *flags, *args)
                self.assertEqual(result.returncode, 0, doc)
                self.assertIn(sandbox, doc['results'][0]['output'])
                result, doc = self.run_cli('run', '--session', sid, '--kind', 'consultation', *args)
                if profile == 'read-only':
                    self.assertEqual(result.returncode, 0, doc)
                    self.assertIn('sandbox_mode="read-only"', doc['results'][0]['output'])
                    self.assertIs(json.loads(registry.read_text())['sessions'][sid]['explicit_consultation'], True)
                    result, doc = self.run_cli('run', '--session', sid, *args)
                    self.assertEqual(result.returncode, 0, doc)
                    self.assertEqual(doc['results'][0]['role'], role)
                    self.assertIn('sandbox_mode="read-only"', doc['results'][0]['output'])
                else:
                    self.assertIn('INCOMPATIBLE_SESSION', result.stdout)
                    before = registry.read_bytes()
                    for restricted in ('review', 'consultation'):
                        host.write_text(json.dumps(dict(raw, role=restricted, profile='read-only')))
                        for intent in ([], ['--kind', 'consultation']):
                            result, doc = self.run_cli('run', '--session', sid, *intent, *args)
                            self.assertNotEqual(result.returncode, 0)
                            self.assertIn('INCOMPATIBLE_SESSION', result.stdout)
                            self.assertEqual(registry.read_bytes(), before)

    def test_explicit_consultation_preserves_reverse_patch_authors(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        for caller, profile, flags, expected in (
                ('reverse-cross-review', 'no-network', [], 'workspace-write'),
                ('reverse-cross-cr', 'full', ['--task', 'new', '--mode', 'full'], 'danger-full-access')):
            worktree = self.root / caller
            self.git(self.repo, 'worktree', 'add', '--detach', str(worktree), base)
            with patch.dict(os.environ, {'HOME': str(self.home)}):
                cli.ensure_private_dirs(cli.state_dir(worktree))
                raw = cli.host_document(worktree, 'claude-code', 'conv-1')
            raw.update(assignment_kind='consultation', profile=profile)
            if profile == 'no-network':
                raw['policy'] = dict(family='codex', repo=str(worktree), fresh_evidence='fixture',
                                     resume_evidence='fixture', local_actions=['read', 'write-workspace'],
                                     delegation_blocked=True, config_isolated=True)
            host = self.root / 'host.json'
            host.write_text(json.dumps(raw))
            recipient = 'codex sol low' if flags else 'codex sol low --task new'
            result, doc = self.run_cli('run', '--host-context', str(host), '--patch-base', base,
                                       '--config', str(cli.core.DEFAULT_CONFIG), *flags, *self.brief(), recipient)
            self.assertEqual(result.returncode, 0, doc)
            self.assertIn(expected, doc['results'][0]['output'])
            self.assertEqual(doc['results'][0]['patch']['base'], base)

    def test_explicit_consultation_does_not_adopt_unknown_permissions(self):
        provider = '00000000-0000-4000-8000-000000000001'
        args = [*self.brief(), 'codex sol low']
        _, doc = self.run_cli('run', '--kind', 'consultation', '--adopt-cli-session', provider, *args)
        self.assertEqual(doc['status'], 'BLOCKED')
        _, doc = self.run_cli('adopt', '--mode', 'read-only', provider, *args)
        registry = self.state() / 'registry' / 'registry.json'
        (self.root / 'brief.txt').write_text('RESUME_FIXTURE')
        sid = doc['session_id']
        result, run = self.run_cli('run', '--kind', 'consultation', '--session', sid, *args)
        self.assertEqual(result.returncode, 0, run)
        self.assertIn('sandbox_mode="read-only"', run['results'][0]['output'])
        self.assertIs(json.loads(registry.read_text())['sessions'][sid]['explicit_consultation'], True)

    def test_explicit_consultation_auto_selection(self):
        base = self.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        args = [*self.brief(), 'codex sol low']
        _, writer = self.run_cli('run', *args)
        _, reader = self.run_cli('run', '--kind', 'consultation', *args)
        self.assertNotEqual(writer['results'][0]['session_id'], reader['results'][0]['session_id'])
        self.assertIn('-s read-only', reader['results'][0]['output'])
        _, doc = self.run_cli('run', '--mode', 'read-only', '--patch-base', base, *args)
        self.assertEqual(doc['status'], 'BLOCKED')
        self.assertIn('patch capture requires an execution profile', doc['reason'])
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            raw = cli.host_document(self.repo, 'claude-code', 'conv-1')
        (self.root / 'SKILL.md').write_text('Fixture only')
        raw['installed_skills'] = {'question': dict(origin='fixture', base=str(self.root))}
        host = self.root / 'host.json'
        (self.root / 'brief.txt').write_text('question RESUME_FIXTURE')
        sid = reader['results'][0]['session_id']
        for kind, flags in [('skill', []), ('consultation', ['--kind', 'skill'])]:
            raw['assignment_kind'] = kind
            host.write_text(json.dumps(raw))
            for selection in (['--mode', 'read-only'], ['--session', sid]):
                result, doc = self.run_cli('run', '--host-context', str(host), *selection, *flags, *args)
                self.assertEqual(result.returncode, 0, doc)
                self.assertEqual(doc['results'][0]['session_id'], sid)
                self.assertIn('sandbox_mode="read-only"', doc['results'][0]['output'])

    def test_explicit_consultation_claude_arguments(self):
        fake = self.bin / 'claude'
        fake.write_text('''#!/usr/bin/env python3
import json, sys, uuid
sys.stdin.read()
args = sys.argv[1:]
sid = args[args.index('--resume') + 1] if '--resume' in args else str(uuid.uuid4())
answer = dict(schema_version=1, status='COMPLETED', output=' '.join(args))
print(json.dumps(dict(session_id=sid, model='claude-opus-5-5', effort='low', result=json.dumps(answer))))
''')
        fake.chmod(0o700)
        args = ['--host-family', 'codex', '--conversation-id', 'c', *self.brief(), 'claude opus low']
        result, doc = self.run_cli('run', '--kind', 'consultation', *args)
        self.assertEqual(result.returncode, 0, doc)
        entry = doc['results'][0]
        self.assertIn('--tools Read,Grep,Glob', entry['output'])
        result, doc = self.run_cli('run', '--session', entry['session_id'], *args)
        self.assertEqual(result.returncode, 0, doc)
        self.assertIn('--tools Read,Grep,Glob', doc['results'][0]['output'])
        self.assertIn('--resume', doc['results'][0]['output'])

    def test_explicit_consultation_cannot_reclassify_legacy_writer(self):
        args = [*self.brief(), 'codex sol low']
        _, run = self.run_cli('run', *args)
        sid = run['results'][0]['session_id']
        registry = self.state() / 'registry' / 'registry.json'
        data = json.loads(registry.read_text())
        row = data['sessions'][sid]
        row.pop('explicit_consultation', None)
        for profile in ('full', 'no-network', 'execution', 'unknown', None):
            if profile:
                row['profile'] = profile
            else:
                del row['profile']
            registry.write_text(json.dumps(data))
            before = registry.read_bytes()
            if profile in (None, 'unknown'):
                result, doc = self.run_cli('run', '--session', sid, *args)
                self.assertEqual(result.returncode, 2, doc)
                self.assertIn('INCOMPATIBLE_SESSION', doc['reason'])
            result, doc = self.run_cli('run', '--kind', 'consultation', '--session', sid, *args)
            self.assertEqual(result.returncode, 2, doc)
            self.assertIn('INCOMPATIBLE_SESSION', result.stdout)
            self.assertEqual(registry.read_bytes(), before)

    def test_mode_read_only_narrows_the_role(self):
        result, doc = self.run_cli('run', '--mode', 'read-only', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        entry = doc['results'][0]
        self.assertEqual((entry['profile'], entry['role']), ('read-only', 'consultation'))
        self.assertIn('-s read-only', entry['output'])

    def test_mode_no_network_needs_a_host_policy(self):
        result, doc = self.run_cli('run', '--mode', 'no-network', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE')
        self.assertIn('execution needs verified scoped host policy', doc['results'][0]['reason'])

    def test_mode_cannot_widen_a_consultation_host(self):
        made, _ = self.run_cli('init-host', '--repo', str(self.repo), '--host-family', 'claude-code',
                               '--conversation-id', 'c', '--role', 'consultation')
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        result, doc = self.run_cli('run', '--mode', 'full', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(doc['status'], 'BLOCKED')
        self.assertIn('widens', doc['reason'])
        result, doc = self.run_cli('run', *self.brief(), 'codex sol low')
        self.assertEqual(doc['results'][0]['profile'], 'read-only')

    def test_unknown_host_family_is_blocked_with_the_fix(self):
        env = {k: v for k, v in self.env.items() if k != 'CLAUDE_CODE_SESSION_ID'}
        result, doc = self.run_cli('run', *self.brief(), 'codex sol low', env=env)
        self.assertEqual(result.returncode, 2)
        self.assertIn('host family unknown: pass --host-family claude-code|codex or --host-context',
                      doc['reason'])
        result, doc = self.run_cli('run', '--host-family', 'claude-code', '--conversation-id', 'c',
                                   *self.brief(), 'codex sol low', env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_outer_flags_as_separate_arguments_and_duplicates(self):
        result, doc = self.run_cli('run', '--task', 'new', '--new', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result, doc = self.run_cli('run', '--task', 'other', *self.brief(), 'codex sol low --task new')
        self.assertEqual(result.returncode, 2)
        self.assertIn('duplicate outer flag', doc['reason'])

    def test_assignment_from_stdin(self):
        result, doc = self.run_cli('run', '--assignment-file', '-', 'codex sol low', input='question from stdin')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        brief = Path(doc['results'][0]['artifacts']['brief']).read_text()
        self.assertIn('question from stdin', brief)

    def test_dry_run_writes_nothing_and_reports_availability(self):
        result, doc = self.run_cli('run', '--dry-run', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(doc['dry_run'])
        recipient = doc['recipients'][0]
        self.assertEqual((recipient['family'], recipient['model'], recipient['effort'], recipient['profile'],
                          recipient['available']), ('codex', 'gpt-6.2-sol', 'low', 'full', True))
        self.assertEqual(recipient['granted']['network'], 'allowed')
        self.assertFalse((self.state() / 'registry').exists())
        self.assertFalse((self.state() / 'artifacts').exists())
        result, doc = self.run_cli('run', '--dry-run', *self.brief(), 'gemini flash')
        self.assertEqual(result.returncode, 1)
        self.assertFalse(doc['recipients'][0]['available'])
        self.assertIn('requires verified adapter support', doc['recipients'][0]['reason'])
        result, doc = self.run_cli('run', '--dry-run', '--mode', 'no-network', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 1)
        recipient = doc['recipients'][0]
        self.assertEqual((recipient['available'], recipient['profile']), (False, 'no-network'))
        self.assertIn('execution needs verified scoped host policy', recipient['reason'])
        self.assertIn('codex no-network: sandbox workspace-write, no network, no write access to .git',
                      doc['warnings'])

    def test_dry_run_reports_the_session_a_run_would_continue(self):
        result, doc = self.run_cli('run', '--dry-run', *self.brief(), 'codex sol low')
        self.assertEqual(doc['recipients'][0]['session'],
                         {'action': 'new', 'reason': 'NEW_SESSION', 'task': 'new', 'session_id': None,
                          'cli_session_id': None, 'earlier_runs': 0})
        self.assertFalse((self.state() / 'registry').exists())
        result, run = self.run_cli('run', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        registry = self.state() / 'registry' / 'registry.json'
        before = registry.read_bytes()
        result, doc = self.run_cli('run', '--dry-run', *self.brief(), 'codex sol low')
        session = doc['recipients'][0]['session']
        self.assertEqual((session['action'], session['reason'], session['earlier_runs']), ('resume', 'RESUME', 1))
        self.assertEqual(session['session_id'], run['results'][0]['session_id'])
        self.assertEqual(session['task'], run['results'][0]['task_id'])
        self.assertTrue(session['cli_session_id'])
        for flag in (('--new',), ('--task', 'new')):
            result, doc = self.run_cli('run', '--dry-run', *flag, *self.brief(), 'codex sol low')
            session = doc['recipients'][0]['session']
            self.assertEqual((session['action'], session['earlier_runs']), ('new', 0), flag)
        self.assertEqual(registry.read_bytes(), before)

    def test_dry_run_blocks_a_resume_without_provider_session(self):
        result, run = self.run_cli('run', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        registry = self.state() / 'registry' / 'registry.json'
        data = json.loads(registry.read_text())
        session = data['sessions'][run['results'][0]['session_id']]
        for key in ('cli_session_id', 'observed_cli_session_id'):
            if key in session:
                session[key] = None
        for past in session['runs']:
            for key in ('cli_session_id', 'observed_cli_session_id', 'launch_cli_session_id'):
                past.pop(key, None)
            past.pop('observed_cli_session_ids', None)
        registry.write_text(json.dumps(data))
        result, doc = self.run_cli('run', '--dry-run', *self.brief(), 'codex sol low')
        preview = doc['recipients'][0]['session']
        self.assertEqual((preview['action'], preview['session_id'], preview['earlier_runs']),
                         ('blocked', run['results'][0]['session_id'], 1))
        self.assertIn('resume identity unavailable', preview['reason'])
        result, again = self.run_cli('run', *self.brief(), 'codex sol low')
        self.assertEqual(again['results'][0]['status'], 'UNAVAILABLE')
        self.assertIn('resume identity unavailable', again['results'][0]['reason'])

    def test_dry_run_decides_recipients_in_order_like_a_run(self):
        result, doc = self.run_cli('run', '--dry-run', '--mode', 'read-only', *self.brief(),
                                   'codex sol low codex sol medium')
        first, second = (r['session'] for r in doc['recipients'])
        self.assertEqual((first['action'], first['reason'], first['task']), ('new', 'NEW_SESSION', 'new'))
        self.assertEqual((second['action'], second['reason'], second['task']),
                         ('new', 'CHANGED_EFFORT', 'new'))
        self.assertFalse((self.state() / 'registry').exists())

    def commit_again(self):
        subprocess.run([GIT, '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                        'commit', '--allow-empty', '-m', 'next target'], check=True, capture_output=True)

    def test_review_of_a_changed_target_starts_a_new_task_unless_continued_explicitly(self):
        args = ('--mode', 'read-only', *self.brief(), 'codex sol low')
        result, first = self.run_cli('run', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        old = first['results'][0]
        result, same = self.run_cli('run', '--dry-run', *args)
        self.assertEqual(same['recipients'][0]['session']['action'], 'resume')
        self.assertNotIn('target_changed', same['recipients'][0]['session'])
        self.commit_again()
        result, doc = self.run_cli('run', '--dry-run', *args)
        session = doc['recipients'][0]['session']
        self.assertEqual((session['action'], session['task'], session['target_changed']),
                         ('new', 'new', True))
        self.assertEqual((session['previous_session_id'], session['previous_task'], session['earlier_runs']),
                         (old['session_id'], old['task_id'], 1))
        self.assertEqual(session['continue_with'], '--session ' + old['session_id'])
        result, doc = self.run_cli('run', '--dry-run', '--session', old['session_id'], *args)
        session = doc['recipients'][0]['session']
        self.assertEqual((session['action'], session['session_id']), ('resume', old['session_id']))
        self.assertNotIn('target_changed', session)
        result, second = self.run_cli('run', *args)
        entry = second['results'][0]
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotEqual(entry['task_id'], old['task_id'])
        self.assertNotEqual(entry['session_id'], old['session_id'])
        self.assertEqual(entry['continuation_skipped']['session_id'], old['session_id'])
        self.assertTrue(any('--session ' + old['session_id'] in w for w in second['warnings']))
        self.commit_again()
        result, third = self.run_cli('run', '--session', old['session_id'], *args)
        entry = third['results'][0]
        # The fake CLI invents a new provider session per call, so the resumed run itself fails.
        self.assertEqual((entry['session_id'], entry['task_id']), (old['session_id'], old['task_id']))
        self.assertNotIn('continuation_skipped', entry)
        self.assertEqual(entry['selection_reason'], 'RESUME')

    def test_dry_run_applies_a_changed_target_found_at_a_later_recipient_to_all(self):
        args = ('--mode', 'read-only', *self.brief())
        result, first = self.run_cli('run', *args, 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.commit_again()
        result, doc = self.run_cli('run', '--dry-run', *args, 'codex sol medium codex sol low')
        sessions = [r['session'] for r in doc['recipients']]
        self.assertEqual([s['task'] for s in sessions], ['new', 'new'], sessions)
        self.assertTrue(all(s['target_changed'] for s in sessions), sessions)
        result, run = self.run_cli('run', *args, 'codex sol medium codex sol low')
        self.assertEqual(len({r['task_id'] for r in run['results']}), 1)
        self.assertNotEqual(run['results'][0]['task_id'], first['results'][0]['task_id'])

    def test_a_host_naming_a_canonical_issue_keeps_its_task_after_a_target_change(self):
        made, _ = self.run_cli('init-host', '--repo', str(self.repo), '--host-family', 'claude-code',
                               '--conversation-id', 'c', '--role', 'review')
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        path = Path(json.loads(made.stdout)['host_context'])
        document = json.loads(path.read_text())
        document['task_context']['canonical_issue'] = 'owner/repo#1'
        path.write_text(json.dumps(document))
        args = ('--host-context', str(path), *self.brief(), 'codex sol low')
        result, first = self.run_cli('run', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.commit_again()
        result, doc = self.run_cli('run', '--dry-run', *args)
        session = doc['recipients'][0]['session']
        self.assertEqual((session['action'], session['task']), ('resume', first['results'][0]['task_id']))
        self.assertNotIn('target_changed', session)

    def test_run_outside_git_works_for_full_and_is_unavailable_for_other_codex_profiles(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        result, doc = self.run_cli('run', '--repo', str(scratch), *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('--skip-git-repo-check', doc['results'][0]['output'])
        for flags in (('--dry-run',), ()):
            result, doc = self.run_cli('run', '--repo', str(scratch), '--mode', 'read-only', *flags,
                                       *self.brief(), 'codex sol low')
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            text = json.dumps(doc)
            self.assertIn('UNAVAILABLE', text)
            self.assertIn('git init', text)

    def test_run_outside_git_reads_the_assignment_from_stdin_once(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        for flags in (('--dry-run',), ()):
            result, doc = self.run_cli('run', '--repo', str(scratch), *flags, '--assignment-file', '-',
                                       'codex sol low', input='question from stdin')
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_adopt_outside_git_stays_blocked(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        result, doc = self.run_cli('run', '--repo', str(scratch), '--adopt-cli-session',
                                   '00000000-0000-4000-8000-000000000001', 'codex sol low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('not a git work tree with a commit', doc['reason'])

    def test_run_outside_git_stays_blocked_for_a_recipient_that_is_not_codex(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        result, doc = self.run_cli('run', '--repo', str(scratch), '--host-family', 'codex', '--conversation-id', 'c',
                                   '--mode', 'read-only', '--dry-run', *self.brief(), 'claude opus low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(doc['status'], 'BLOCKED')
        self.assertIn('not a git work tree with a commit', doc['reason'])

    def test_an_unavailable_recipient_does_not_start_a_new_task(self):
        args = ('--repo', str(self.repo), '--mode', 'read-only', *self.brief(), 'codex sol low')
        result, first = self.run_cli('run', *args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        import shutil
        shutil.rmtree(self.repo / '.git')  # the workspace is no repository any more
        result, doc = self.run_cli('run', *args)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(doc['results'][0]['status'], 'UNAVAILABLE')
        self.assertNotIn('continuation_skipped', doc['results'][0])
        self.assertFalse(any('started a new task' in w for w in doc['warnings']), doc['warnings'])

    def test_a_fifo_as_dot_git_does_not_stall_the_work_tree_check(self):
        from cli_transport import has_git_work_tree
        fifo = self.root / 'fifo-repo'
        fifo.mkdir()
        os.mkfifo(fifo / '.git')
        self.assertFalse(has_git_work_tree(fifo))

    def test_a_declared_root_outside_the_workspace_makes_claude_unavailable_in_dry_run(self):
        host = HostContext(load_config(host_config={'schema_version': 1, 'agents': {'claude-code': {
            'models': {'claude-opus-5-5': ['low']}, 'default_model': 'claude-opus-5-5', 'default_effort': 'low',
            'profiles': ['read-only'], 'capabilities': {'read-only': 'supported'}}}},
            role='consultation', profile='read-only'),
            TaskContext(str(self.root / 'registry'), 'repo', 'c'), 'codex', str(self.repo),
            str(self.root / 'artifacts'), {}, required_roots=('/somewhere/else',))
        recipient = cli.dry_run(Request('x', agent_groups=()), host)['recipients'][0]
        self.assertFalse(recipient['available'], recipient)
        self.assertIn('cannot read', recipient['reason'])

    def test_a_linked_worktree_without_its_own_head_is_no_work_tree(self):
        from cli_transport import has_git_work_tree
        common = self.root / 'common'
        common.mkdir()
        (common / 'HEAD').write_text('ref: refs/heads/main\n')
        linked = self.root / 'linked'
        linked.mkdir()
        gitdir = common / 'worktrees' / 'linked'
        gitdir.mkdir(parents=True)
        (gitdir / 'commondir').write_text('../..\n')
        (linked / '.git').write_text('gitdir: ' + str(gitdir) + '\n')
        self.assertFalse(has_git_work_tree(linked))
        (gitdir / 'HEAD').write_text('ref: refs/heads/main\n')
        self.assertTrue(has_git_work_tree(linked))

    def test_a_stale_gitlink_does_not_block_a_full_run_outside_git(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        (scratch / '.git').write_text('gitdir: ' + str(self.root / 'gone') + '\n')
        result, doc = self.run_cli('run', '--repo', str(scratch), *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        (self.root / 'backup').mkdir()  # the directory outlived its Git metadata
        other = self.root / 'scratch-two'
        other.mkdir()
        (other / '.git').write_text('gitdir: ' + str(self.root / 'backup') + '\n')
        result, doc = self.run_cli('run', '--repo', str(other), *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_git_advice_works_after_a_refused_run(self):
        scratch = self.root / 'scratch'
        scratch.mkdir()
        result, doc = self.run_cli('run', '--repo', str(scratch), '--mode', 'read-only', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('git init', json.dumps(doc))
        for args in (['init'], ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                'commit', '--allow-empty', '-m', 'initial']):
            subprocess.run([GIT, '-C', str(scratch), *args], check=True, capture_output=True)
        result, doc = self.run_cli('run', '--repo', str(scratch), '--mode', 'read-only', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_repository_without_a_commit_still_blocks_a_run(self):
        empty = self.root / 'empty'
        empty.mkdir()
        subprocess.run([GIT, '-C', str(empty), 'init'], check=True, capture_output=True)
        result, doc = self.run_cli('run', '--repo', str(empty), *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(doc['status'], 'BLOCKED')

    def test_dry_run_reports_a_blocked_selection(self):
        result, doc = self.run_cli('run', '--dry-run', '--task', 'nope', *self.brief(), 'codex sol low')
        self.assertEqual(doc['recipients'][0]['session'], {'action': 'blocked', 'reason': 'UNKNOWN_TASK'})

    def test_identical_recipients_are_blocked_before_any_launch(self):
        result, doc = self.run_cli('run', '--mode', 'read-only', *self.brief(), 'codex sol low codex sol low')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(doc['status'], 'BLOCKED')
        self.assertIn('duplicate recipient', doc['reason'])
        self.assertFalse((self.state() / 'artifacts').exists())
        result, doc = self.run_cli('run', '--dry-run', '--mode', 'read-only', *self.brief(), 'codex codex')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('duplicate recipient', doc['reason'])
        result, doc = self.run_cli('run', '--dry-run', '--mode', 'read-only', *self.brief(),
                                   'codex sol low codex sol high')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(doc['recipients']), 2)

    def test_legacy_invocation_still_works(self):
        host = self.root / 'host.json'
        host.write_text(json.dumps({'task_context': {'registry_path': str(self.root / 'reg'),
            'repo': str(self.repo), 'conversation_id': 'c'}, 'role': 'consultation', 'profile': 'read-only',
            'host_family': 'claude', 'workspace': str(self.repo), 'artifact_root': str(self.root / 'art'),
            'target_identity': {'tree': 'x'}, 'environment': {'PATH': str(self.bin), 'HOME': str(self.home)}}))
        result, doc = self.run_cli('--host-context', str(host), *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(doc['results'][0]['profile'], 'read-only')
        status, listing = self.run_cli('--host-context', str(host), '--status')
        self.assertEqual(len(listing['sessions']), 1)
        self.assertIn('result_path', listing['sessions'][0])


class InitHostTests(CliFixture):
    def test_init_host_writes_a_private_host_json_once(self):
        args = ('init-host', '--repo', str(self.repo), '--host-family', 'codex', '--conversation-id', 'c1')
        result, doc = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = Path(doc['host_context'])
        self.assertEqual(oct(path.stat().st_mode & 0o777), '0o600')
        written = json.loads(path.read_text())
        self.assertEqual((written['host_family'], written['role'], written['task_context']['conversation_id']),
                         ('codex', 'execution', 'c1'))
        self.assertNotIn('target_identity', written)
        again, doc = self.run_cli(*args)
        self.assertEqual(again.returncode, 2)
        self.assertEqual(doc['status'], 'BLOCKED')
        forced, doc = self.run_cli(*args, '--force')
        self.assertEqual(forced.returncode, 0, forced.stdout + forced.stderr)

    def test_force_preserves_mcp_requirement(self):
        args = ('init-host', '--repo', str(self.repo), '--host-family', 'codex', '--conversation-id', 'c1')
        _, doc = self.run_cli(*args)
        path = Path(doc['host_context'])
        original = json.loads(path.read_text())
        for value in (True, False, "invalid"):
            path.write_text(json.dumps(dict(original, require_mcp_isolation=value)))
            result, doc = self.run_cli(*args, '--force')
            self.assertEqual(result.returncode, 0 if type(value) is bool else 2, doc)
            self.assertEqual(json.loads(path.read_text())['require_mcp_isolation'], value)

    def test_init_host_needs_a_family(self):
        result, doc = self.run_cli('init-host', '--repo', str(self.repo), env={
            'PATH': str(self.bin), 'HOME': str(self.home)})
        self.assertEqual(result.returncode, 2)
        self.assertEqual(doc['status'], 'BLOCKED')

    def test_same_named_repositories_do_not_share_state(self):
        other = self.root / 'elsewhere' / 'repo'
        other.mkdir(parents=True)
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            self.assertNotEqual(cli.state_dir(self.repo), cli.state_dir(other))
            self.assertEqual(cli.state_dir(self.repo), cli.state_dir(str(self.repo)))

    def test_host_json_of_another_repository_is_refused(self):
        made, doc = self.run_cli('init-host', '--repo', str(self.repo), '--host-family', 'claude-code',
                                 '--conversation-id', 'c')
        path = Path(doc['host_context'])
        written = json.loads(path.read_text())
        written['workspace'] = str(self.root / 'somewhere-else')
        path.write_text(json.dumps(written))
        result, doc = self.run_cli('run', *self.brief(), 'codex sol low')
        self.assertEqual(result.returncode, 2)
        self.assertIn('host.json belongs to another repository', doc['reason'])

    def test_host_document_that_is_not_an_object_is_blocked_not_a_traceback(self):
        made, doc = self.run_cli('init-host', '--repo', str(self.repo), '--host-family', 'claude-code',
                                 '--conversation-id', 'c')
        stored = Path(doc['host_context'])
        loose = self.root / 'loose.json'
        for body in ('[]', 'null', '"x"', '3'):
            stored.write_text(body)
            loose.write_text(body)
            for args in (('status', '--json'), ('run', '--dry-run', *self.brief(), 'codex sol low'),
                         ('status', '--json', '--host-context', str(loose))):
                with self.subTest(body=body, args=args):
                    result, out = self.run_cli(*args)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertNotIn('Traceback', result.stderr)
                    self.assertEqual(out['status'], 'BLOCKED')
                    self.assertIn('JSON object', out['reason'])


class StatusTests(CliFixture):
    def test_status_text_json_and_filters(self):
        self.run_cli('run', '--label', 'first', *self.brief(), 'codex sol low')
        self.run_cli('run', '--label', 'second', '--new', *self.brief(), 'codex sol low')
        text, _ = self.run_cli('status')
        lines = [line for line in text.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2, text.stdout)
        self.assertIn('codex', lines[0])
        as_json, doc = self.run_cli('status', '--json')
        self.assertEqual(len(doc['sessions']), 2)
        sid = doc['sessions'][0]['session_id']
        _, one = self.run_cli('status', '--json', '--session', sid)
        self.assertEqual([r['session_id'] for r in one['sessions']], [sid])
        _, active = self.run_cli('status', '--json', '--active')
        self.assertEqual(active['sessions'], [])
        self.assertTrue(all(row['result_path'].endswith('result.json') for row in doc['sessions']))

    def test_status_json_is_a_delegated_sessions_file(self):
        # A checkpoint tool reads the saved output of status --json as its list of delegated
        # sessions: a root object with sessions, each row carrying these eight keys, no NaN.
        self.run_cli('run', *self.brief(), 'codex sol low')
        result, doc = self.run_cli('status', '--json')

        def refuse(name):
            raise ValueError(name)

        json.loads(result.stdout, parse_constant=refuse)
        self.assertIsInstance(doc['sessions'], list)
        keys = {'session_id', 'task', 'family', 'model', 'effort', 'cli_session_id', 'state', 'alive'}
        self.assertTrue(doc['sessions'])
        for row in doc['sessions']:
            self.assertLessEqual(keys, set(row))


class StatusTextTests(CliFixture):
    def test_text_row_shows_the_result_path(self):
        self.run_cli('run', '--label', 'first', *self.brief(), 'codex sol low')
        text, _ = self.run_cli('status')
        self.assertTrue(text.stdout.strip().endswith('result.json'), text.stdout)
        self.assertIn('first', text.stdout)
        row = {'session_id': 's', 'state': 'running', 'family': 'codex', 'model': 'm', 'effort': 'low',
               'elapsed_seconds': None, 'label': None, 'result_path': None}
        self.assertTrue(cli.format_rows([row]).endswith(' - -'))


class StateSafetyTests(CliFixture):
    ARGS = ('init-host', '--host-family', 'codex', '--conversation-id', 'c1')

    def test_symlinked_or_open_state_dir_is_refused(self):
        state = self.state()
        state.parent.mkdir(parents=True, mode=0o700)
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir(mode=0o700)
        state.symlink_to(elsewhere)
        result, doc = self.run_cli(*self.ARGS, '--repo', str(self.repo))
        self.assertEqual((result.returncode, doc['status']), (2, 'BLOCKED'), result.stdout + result.stderr)
        self.assertEqual(list(elsewhere.iterdir()), [])
        state.unlink()
        state.mkdir(mode=0o755)
        state.chmod(0o755)
        result, doc = self.run_cli(*self.ARGS, '--repo', str(self.repo))
        self.assertEqual((result.returncode, doc['status']), (2, 'BLOCKED'), result.stdout + result.stderr)
        self.assertFalse((state / 'host.json').exists())

    def test_force_does_not_write_through_a_staging_symlink(self):
        args = cli.build_parser('init-host').parse_args([*self.ARGS[1:], '--repo', str(self.repo), '--force'])
        with patch.dict(os.environ, {'HOME': str(self.home)}):
            state = cli.state_dir(self.repo)
            cli.ensure_private_dirs(state)
            victim = self.root / 'victim.txt'
            victim.write_text('keep')
            (state / '.host.json.4242').symlink_to(victim)
            with patch('cross_agent_cli.os.getpid', return_value=4242):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli._init_host(args), 0)
        self.assertEqual(victim.read_text(), 'keep')
        self.assertEqual(oct((state / 'host.json').stat().st_mode & 0o777), '0o600')
        self.assertEqual(sorted(p.name for p in state.iterdir()), ['.host.json.4242', 'host.json'])


class HelperTests(unittest.TestCase):
    def test_merge_outer_flags(self):
        self.assertEqual(cli.merge_outer_flags('codex [a]', None, None, False), 'codex [a]')
        self.assertEqual(cli.merge_outer_flags('codex [a]', 'new', 's 1', True),
                         "codex [a] --task new --session 's 1' --new")
        self.assertEqual(cli.merge_outer_flags(None, None, None, True), '--new')
        self.assertIsNone(cli.merge_outer_flags(None, None, None, False))

    def test_filter_and_format_rows(self):
        rows = [{'session_id': 'a', 'state': 'running', 'alive': True, 'family': 'codex',
                 'model': 'm', 'effort': 'low', 'elapsed_seconds': 3, 'label': 'x', 'result_path': None},
                {'session_id': 'b', 'state': 'completed', 'alive': None, 'family': 'codex',
                 'model': 'm', 'effort': 'low', 'elapsed_seconds': 5, 'label': None, 'result_path': '/r/result.json'}]
        self.assertEqual([r['session_id'] for r in cli.filter_rows(rows, active=True)], ['a'])
        self.assertEqual([r['session_id'] for r in cli.filter_rows(rows, session='b')], ['b'])
        text = cli.format_rows(rows)
        self.assertEqual(len(text.splitlines()), 2)
        self.assertIn('running', text.splitlines()[0])
        self.assertIn('x', text.splitlines()[0])

    def test_detect_host(self):
        self.assertEqual(cli.detect_host({'CLAUDE_CODE_SESSION_ID': 's'}), ('claude-code', 's'))
        self.assertEqual(cli.detect_host({'CODEX_THREAD_ID': 't'}), ('codex', 't'))
        self.assertEqual(cli.detect_host({}), (None, None))

    def test_git_target_identity(self):
        if not os.path.exists(GIT):
            self.skipTest('git is required')
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([GIT, '-C', tmp, 'init'], check=True, capture_output=True)
            subprocess.run([GIT, '-C', tmp, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                            'commit', '--allow-empty', '-m', 'i'], check=True, capture_output=True)
            old = cli.GIT
            cli.GIT = GIT
            try:
                before = cli.git_target_identity(tmp)
                (Path(tmp) / 'new.txt').write_text('x')
                after = cli.git_target_identity(tmp)
                self.assertEqual(set(before), {'tree', 'head', 'status_digest'})
                self.assertEqual(before['tree'], after['tree'])
                self.assertNotEqual(before['status_digest'], after['status_digest'])
                with tempfile.TemporaryDirectory() as plain:
                    with self.assertRaises(ValueError):
                        cli.git_target_identity(plain)
            finally:
                cli.GIT = old


class ControlFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        config = {'schema_version': 1, 'agents': {'codex': {
            'models': {'gpt-6.2-sol': ['low']}, 'default_model': 'gpt-6.2-sol', 'default_effort': 'low',
            'profiles': ['read-only', 'no-network', 'full'],
            'capabilities': {'read-only': 'supported', 'no-network': 'supported', 'full': 'supported'}}}}
        self.ctx = TaskContext(str(self.root / 'registry'), str(self.root), 'conversation')
        self.host = HostContext(load_config(host_config=config, role='execution', profile='full'),
                                self.ctx, 'claude', str(self.root), str(self.root / 'artifacts'), {})
        agent = AgentChoice('codex', 'gpt-6.2-sol', 'low', 'execution', 'full', False)
        self.decision = select_session(Request('x'), self.ctx, agent, 'execution', 'full')
        (self.root / 'artifact').mkdir()

    def start_run(self):
        return reserve_session(self.ctx, self.decision, str(self.root / 'artifact'))

    def finish_run(self, run_id):
        finish_session(self.ctx, self.decision.session_id, run_id, 'completed')


class CancelTests(ControlFixture):
    def test_unknown_not_running_and_pid_mismatch(self):
        sent = []
        kill = lambda pid, sig: sent.append((pid, sig))
        self.assertEqual(cli.cancel(self.host, 'nope', kill=kill)['reason'], 'UNKNOWN_SESSION')
        self.assertEqual(cli.cancel(self.host, self.decision.session_id, kill=kill)['reason'], 'NOT_RUNNING')
        run_id = self.start_run()
        for other in ('vim notes', 'cat cross_agent.py.bak', 'python3 /x/not_cross_agent.py', '',
                      'python3 /other/worker.py /x/cross_agent.py', '/usr/bin/python3 /a b/cross_agent.py'):
            with self.subTest(command=other):
                mismatch = cli.cancel(self.host, self.decision.session_id, kill=kill, command=lambda pid: other)
                self.assertEqual((mismatch['status'], mismatch['reason']), ('BLOCKED', 'PID_MISMATCH'))
        self.assertEqual(sent, [])
        self.finish_run(run_id)
        self.assertEqual(cli.cancel(self.host, self.decision.session_id, kill=kill)['reason'], 'NOT_RUNNING')

    def test_cancel_signals_the_launcher_with_sigterm(self):
        self.start_run()
        for command in ('python3 /x/cross_agent.py run codex', '/usr/bin/python3 -B /x/cross_agent.py --status'):
            with self.subTest(command=command):
                sent = []
                answer = cli.cancel(self.host, self.decision.session_id,
                                    kill=lambda pid, sig: sent.append((pid, sig)), command=lambda pid: command)
                self.assertEqual((answer['status'], answer['signalled'], answer['pid']),
                                 ('COMPLETED', True, os.getpid()))
                self.assertEqual(sent, [(os.getpid(), signal.SIGTERM)])

    def test_dead_process_is_not_running(self):
        self.start_run()
        with patch('cross_agent_cli.os.kill', side_effect=ProcessLookupError):
            answer = cli.cancel(self.host, self.decision.session_id, kill=lambda *a: None,
                                command=lambda pid: 'python3 /x/cross_agent.py')
        self.assertEqual(answer['reason'], 'NOT_RUNNING')

    def test_process_vanishing_before_the_signal_is_not_running(self):
        self.start_run()
        def kill(pid, sig):
            raise ProcessLookupError()
        answer = cli.cancel(self.host, self.decision.session_id, kill=kill,
                            command=lambda pid: 'python3 /x/cross_agent.py run')
        self.assertEqual((answer['status'], answer['reason']), ('BLOCKED', 'NOT_RUNNING'))


class CancelStartTimeTests(ControlFixture):
    def test_process_started_after_the_run_is_a_reused_pid(self):
        self.start_run()
        sent = []
        run_started = cli._session_and_run(self.host, self.decision.session_id)[1]['started_at']
        command = lambda pid: 'python3 /x/cross_agent.py run'
        for label, started, expected in (('later', run_started + 3600, 'PID_MISMATCH'),
                                         ('unreadable', None, 'PID_MISMATCH'),
                                         ('earlier', run_started - 60, None),
                                         ('within tolerance', run_started + 1, None)):
            with self.subTest(label=label):
                answer = cli.cancel(self.host, self.decision.session_id,
                                    kill=lambda pid, sig: sent.append(pid), command=command,
                                    started=lambda pid, started=started: started)
                self.assertEqual(answer.get('reason'), expected)
        self.assertEqual(sent, [os.getpid()] * 2)

    def test_elapsed_time_parsing(self):
        self.assertEqual(cli._parse_etime('05'), 5)
        self.assertEqual(cli._parse_etime('01:05'), 65)
        self.assertEqual(cli._parse_etime('2:01:05'), 7265)
        self.assertEqual(cli._parse_etime('3-02:01:05'), 3 * 86400 + 7265)
        for bad in ('', 'x', '1:2:3:4', '-1', '1-x'):
            with self.subTest(bad=bad):
                self.assertIsNone(cli._parse_etime(bad))

    def test_real_process_start_is_close_to_now(self):
        if not os.path.exists(cli.PS):
            self.skipTest('/bin/ps is required')
        started = cli._process_start(os.getpid())
        self.assertIsNotNone(started)
        self.assertLessEqual(started, time.time() + 2)


class WaitTimeoutArgumentTests(CliFixture):
    def test_non_finite_or_negative_timeout_is_a_usage_error(self):
        for value in ('nan', 'inf', '-inf', '-1', 'abc'):
            with self.subTest(value=value):
                result, _ = self.run_cli('wait', 'sid', '--timeout', value)
                self.assertEqual(result.returncode, 2)
                self.assertIn('--timeout', result.stderr)

    def test_zero_and_positive_timeouts_are_accepted_by_the_parser(self):
        for value in ('0', '2.5'):
            self.assertEqual(cli.build_parser('wait').parse_args(['sid', '--timeout', value]).timeout, float(value))


class EarlyCancelTests(ControlFixture):
    def test_sigterm_between_reservation_and_launch_is_recorded(self):
        def interrupted(*args, **kwargs):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)
        request = Request('x', agent_groups=())
        from cross_agent import dispatch
        from cross_agent_request import parse_request
        with cli.sigterm_as_interrupt(), patch.object(cli.transport, 'build_run_command', interrupted):
            result = dispatch(parse_request('codex sol low --new [work]'), self.host)
        entry = result.results[0]
        self.assertEqual((entry['status'], entry['reason']), ('CANCELLED', 'SIGNAL'))
        self.assertEqual(core_state_last_run(self.ctx, entry['session_id'])['status'], 'failed')
        self.assertTrue(Path(entry['artifacts']['result']).is_file())
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)


class DryRunOutsideGitTests(ControlFixture):
    def preview(self, role, profile):
        config = {'schema_version': 1, 'agents': {'codex': {
            'models': {'gpt-6.2-sol': ['low']}, 'default_model': 'gpt-6.2-sol', 'default_effort': 'low',
            'profiles': ['read-only', 'full'],
            'capabilities': {'read-only': 'supported', 'full': 'supported'}}}}
        host = HostContext(load_config(host_config=config, role=role, profile=profile), self.ctx, 'claude',
                           str(self.root), str(self.root / 'artifacts'), {})
        return cli.dry_run(Request('x', agent_groups=()), host)['recipients'][0]

    def test_codex_non_full_profiles_are_unavailable_and_full_stays_available(self):
        self.assertTrue(self.preview('execution', 'full')['available'])
        recipient = self.preview('consultation', 'read-only')
        self.assertFalse(recipient['available'], recipient)
        self.assertIn('UNAVAILABLE', recipient['reason'])
        self.assertIn('git init', recipient['reason'])
        (self.root / '.git').mkdir()
        self.assertFalse(self.preview('consultation', 'read-only')['available'])  # an empty .git is no repository
        (self.root / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        self.assertTrue(self.preview('consultation', 'read-only')['available'])


class DryRunResumeEvidenceTests(ControlFixture):
    def test_a_resumed_session_needs_the_resume_evidence(self):
        (self.root / '.git').mkdir(exist_ok=True)
        (self.root / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        config = {'schema_version': 1, 'agents': {'codex': {
            'models': {'gpt-6.2-sol': ['low']}, 'default_model': 'gpt-6.2-sol', 'default_effort': 'low',
            'profiles': ['no-network'], 'capabilities': {'no-network': 'supported'}}}}
        def preview(resume_evidence):
            policy = cli.transport.VerifiedProfilePolicy('codex', str(self.root), 'owner attested', resume_evidence,
                                                     ('read', 'write-workspace'), True, True)
            host = HostContext(load_config(host_config=config, role='execution', profile='no-network'),
                               self.ctx, 'claude', str(self.root), str(self.root / 'artifacts'), {},
                               policy=policy)
            def resume(entry, *args):
                entry['session'] = {'action': 'resume'}
            with patch.object(cli, '_preview_session', resume):
                return cli.dry_run(Request('x', agent_groups=()), host)['recipients'][0]
        self.assertTrue(preview('owner attested')['available'])
        recipient = preview(['not text'])
        self.assertFalse(recipient['available'], recipient)
        self.assertIn('resume_evidence', recipient['reason'])


class PublishTests(ControlFixture):
    def test_result_appears_only_complete(self):
        import cross_agent
        final = self.root / 'result.json'
        seen = []
        real = os.replace
        def spy(src, dst):
            seen.append((final.exists(), json.loads(Path(src).read_text())))
            real(src, dst)
        with patch.object(cross_agent.os, 'replace', spy):
            cross_agent._publish(final, {'status': 'COMPLETED'})
        self.assertEqual(seen, [(False, {'status': 'COMPLETED'})])
        self.assertEqual(oct(final.stat().st_mode & 0o777), '0o600')
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith('.result')], [])


class ReservationCancelTests(ControlFixture):
    def test_sigterm_while_the_reservation_is_published_still_releases_the_run(self):
        import cross_agent
        real = cross_agent.reserve_session
        def late_signal(*args, **kwargs):
            run_id = real(*args, **kwargs)
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.2)
            return run_id
        with cli.sigterm_as_interrupt(), patch.object(cross_agent, 'reserve_session', late_signal):
            result = cross_agent.dispatch(cross_agent.parse_request('codex sol low --new [work]'), self.host)
        entry = result.results[0]
        self.assertEqual((entry['status'], entry['reason']), ('CANCELLED', 'SIGNAL'))
        self.assertEqual(core_state_last_run(self.ctx, entry['session_id'])['status'], 'failed')
        self.assertTrue(Path(entry['artifacts']['result']).is_file())


def core_state_last_run(ctx, session_id):
    import cross_agent_state as store
    return store.read_registry(ctx)['sessions'][session_id]['runs'][-1]


class WaitTests(ControlFixture):
    def clock(self):
        state = {'now': 0.0}
        def sleep(seconds):
            state['now'] += seconds
        return (lambda: state['now']), sleep

    def test_finished_run_returns_at_once(self):
        result = self.root / 'result.json'
        result.write_text('{}')
        run_id = self.start_run()
        finish_session(self.ctx, self.decision.session_id, run_id, 'completed', result_path=str(result))
        clock, sleep = self.clock()
        code, row = cli.wait(self.host, self.decision.session_id, 10, sleep=sleep, clock=clock)
        self.assertEqual((code, row['timed_out'], row['state']), (0, False, 'completed'))

    def test_finished_run_without_a_result_path_is_not_success(self):
        self.finish_run(self.start_run())
        clock, sleep = self.clock()
        code, row = cli.wait(self.host, self.decision.session_id, 10, sleep=sleep, clock=clock)
        self.assertEqual((code, row['state'], row['result_missing'], row['timed_out']),
                         (1, 'completed', True, False))

    def test_running_run_times_out_with_exit_3(self):
        self.start_run()
        clock, sleep = self.clock()
        code, row = cli.wait(self.host, self.decision.session_id, 5, interval=2, sleep=sleep, clock=clock)
        self.assertEqual((code, row['timed_out'], row['state']), (3, True, 'running'))
        self.assertGreaterEqual(row['waited_seconds'], 5)

    def test_dead_launcher_ends_the_wait(self):
        self.start_run()
        clock, sleep = self.clock()
        with patch('cross_agent.os.kill', side_effect=ProcessLookupError):
            code, row = cli.wait(self.host, self.decision.session_id, 5, sleep=sleep, clock=clock)
        # No result.json will ever appear: success would be a false claim.
        self.assertEqual((code, row['alive'], row['result_missing'], row['timed_out']), (1, False, True, False))

    def test_finished_run_waits_for_the_result_file(self):
        result = self.root / 'result.json'
        run_id = self.start_run()
        finish_session(self.ctx, self.decision.session_id, run_id, 'completed', result_path=str(result))
        clock, base_sleep = self.clock()
        calls = []
        def publish_then_sleep(seconds):
            calls.append(seconds)
            result.write_text('{}')
            base_sleep(seconds)
        code, row = cli.wait(self.host, self.decision.session_id, 10, interval=2,
                             sleep=publish_then_sleep, clock=clock)
        self.assertEqual((code, row['timed_out'], len(calls)), (0, False, 1))
        result.unlink()
        clock, sleep = self.clock()
        code, row = cli.wait(self.host, self.decision.session_id, 4, interval=2, sleep=sleep, clock=clock)
        self.assertEqual((code, row['timed_out'], row['state']), (3, True, 'completed'))

    def test_unknown_session_is_blocked(self):
        clock, sleep = self.clock()
        code, answer = cli.wait(self.host, 'nope', 5, sleep=sleep, clock=clock)
        self.assertEqual((code, answer['status'], answer['reason']), (2, 'BLOCKED', 'UNKNOWN_SESSION'))


class ShowTests(CliFixture):
    def saved_run(self, *recipients):
        result, _ = self.run_cli('run', '--repo', str(self.repo), *self.brief(), *recipients)
        path = self.root / 'result.out'
        path.write_text(result.stdout)
        return path

    def test_show_prints_status_and_text_of_a_run(self):
        path = self.saved_run('codex sol low')
        shown, _ = self.run_cli('show', str(path))
        self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
        header, _, text = shown.stdout.partition('\n')
        self.assertTrue(header.startswith('[1/1] COMPLETED codex gpt-6.2-sol low session='), header)
        self.assertIn('danger-full-access', text)

    def test_show_reads_a_result_json_from_status(self):
        self.saved_run('codex sol low')
        _, doc = self.run_cli('status', '--json')
        shown, _ = self.run_cli('show', doc['sessions'][0]['result_path'])
        self.assertEqual(shown.returncode, 0, shown.stdout + shown.stderr)
        self.assertIn('[1/1] COMPLETED', shown.stdout)

    def test_show_lists_every_recipient_and_fails_on_a_failed_one(self):
        path = self.root / 'two.json'
        path.write_text(json.dumps({'schema_version': 1, 'results': [
            {'status': 'COMPLETED', 'family': 'codex', 'output': 'first'},
            {'status': 'UNAVAILABLE', 'family': 'claude-code', 'reason': 'not configured'}]}))
        shown, _ = self.run_cli('show', str(path))
        self.assertEqual(shown.returncode, 1)
        self.assertIn('[1/2] COMPLETED codex', shown.stdout)
        self.assertIn('[2/2] UNAVAILABLE claude-code', shown.stdout)
        self.assertTrue(shown.stdout.rstrip().endswith('not configured'))

    def test_show_refuses_a_file_that_is_not_a_run_result(self):
        for name, body in (('error.txt', 'Traceback (most recent call last): boom'),
                           ('other.json', json.dumps({'schema_version': 1, 'dry_run': True, 'recipients': []})),
                           ('empty.json', json.dumps({'results': []})),
                           ('list.json', '[]')):
            (self.root / name).write_text(body)
            shown, doc = self.run_cli('show', str(self.root / name))
            self.assertEqual((shown.returncode, doc['status'] if doc else None), (2, 'BLOCKED'), name)
            self.assertIn('not a run result', doc['reason'])
        shown, doc = self.run_cli('show', str(self.root / 'missing.json'))
        self.assertEqual((shown.returncode, doc['status']), (2, 'BLOCKED'))


class CancelEndToEnd(CliFixture):
    def test_cancel_stops_a_running_launcher_and_wait_sees_it(self):
        if not os.path.exists(cli.PS):
            self.skipTest('/bin/ps is required')
        (self.root / 'sleep.txt').write_text('SLEEP')
        proc = subprocess.Popen([sys.executable, SCRIPT, 'run', '--repo', str(self.repo),
                                 '--assignment-file', str(self.root / 'sleep.txt'), 'codex sol low'],
                                env=self.env, cwd=str(self.repo), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        row = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and row is None:
            _, doc = self.run_cli('status', '--json', '--active')
            row = doc['sessions'][0] if doc and doc['sessions'] else None
            time.sleep(0.2)
        self.assertIsNotNone(row, 'launcher run never appeared as active')
        cancelled, answer = self.run_cli('cancel', row['session_id'])
        self.assertEqual(cancelled.returncode, 0, cancelled.stdout + cancelled.stderr)
        self.assertTrue(answer['signalled'])
        waited, final = self.run_cli('wait', row['session_id'], '--timeout', '20')
        self.assertEqual(waited.returncode, 0, waited.stdout + waited.stderr)
        self.assertFalse(final['timed_out'])
        proc.wait(timeout=20)
        result = json.loads(Path(final['result_path']).read_text())
        self.assertEqual((result['status'], result['reason']), ('CANCELLED', 'SIGNAL'))


if __name__ == '__main__':
    unittest.main()
