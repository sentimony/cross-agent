import unittest
from unittest import mock

import json

import os

from pathlib import Path

import tempfile

from dataclasses import replace

from cross_agent import HostContext, dispatch

from cross_agent_request import load_config, parse_request

from cross_agent_state import TaskContext

from test_voice_status import connect, heard, speaks

# The fake codex reports the model and effort it was launched with.
SESSION_META = ("print(json.dumps({'type':'session_meta','payload':{'model':args[args.index('-m')+1],"
                "'reasoning_effort':args[args.index('-m')+3].split('\"')[1]}}),flush=True)")


class ProcessContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / '.git').mkdir()  # Codex profiles other than full need a git workspace
        (self.root / '.git' / 'HEAD').write_text('ref: refs/heads/main\n')
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        import sys
        (self.bin / 'python3').symlink_to(sys.executable)
        fixture = '''#!/usr/bin/env python3
import sys,json,uuid,time,os
from pathlib import Path
brief=sys.stdin.read()
args=sys.argv[1:]
if 'SLEEP' in brief:
 print('partial',flush=True)
 time.sleep(20)
sid=args[-2] if 'resume' in args else str(uuid.uuid4())
print(json.dumps({'type':'thread.started','thread_id':sid}),flush=True)
print(json.dumps({'type':'session_meta','payload':{'model':args[args.index('-m')+1],'reasoning_effort':args[args.index('-m')+3].split('"')[1]}}),flush=True)
value={'schema_version':1,'status':'COMPLETED','output':'done'}
if 'REPORT_' in brief:
 value['output']=brief[brief.index('REPORT_'):].split()[0].strip('[]')
if 'HANDOFF' in brief and 'Host answer' not in brief:
 value.update(status='CONSULTATION_REQUIRED',handoff={'question':'Which?','options':['A','B'],'evidence':[],'consultants':['claude-code']})
if 'MISMATCH' in brief:
 print(json.dumps({'type':'session_meta','payload':{'model':'wrong','reasoning_effort':'low'}}))
Path(args[args.index('-o')+1]).write_text(json.dumps(value))
'''
        (self.bin / 'codex').write_text(fixture)
        (self.bin / 'codex').chmod(0o700)
        self.policy = {'schema_version': 1, 'agents': {'codex': {
            'models': {'gpt-6.2-sol': ['low', 'medium']}, 'default_model': 'gpt-6.2-sol',
            'default_effort': 'low', 'profiles': ['read-only'],
            'capabilities': {'read-only': 'supported'}}}}
        self.host = HostContext(load_config(host_config=self.policy, role='consultation', profile='read-only'),
                    TaskContext(str(self.root / 'registry'), str(self.root), 'conversation'),
                    'claude', str(self.root), str(self.root / 'artifacts'), {'tree': 'snapshot'},
                    environment={'PATH': str(self.bin), 'HOME': str(self.root)},
                    timeout_seconds=2, kill_grace_seconds=.1)

    def cli_base(self):
        import sys
        config = self.root / 'config.json'
        config.write_text(json.dumps(self.policy))
        host = self.root / 'host.json'
        host.write_text(json.dumps({'task_context': {'registry_path': str(self.root / 'registry'),
            'repo': str(self.root), 'conversation_id': 'conversation'}, 'role': 'consultation',
            'profile': 'read-only', 'host_family': 'claude', 'workspace': str(self.root),
            'artifact_root': str(self.root / 'artifacts'), 'target_identity': {'tree': 'snapshot'},
            'environment': {'PATH': str(self.bin), 'HOME': str(self.root)}, 'timeout_seconds': 2}))
        return [sys.executable, str(Path(__file__).with_name('cross_agent.py')),
                '--host-context', str(host), '--config', str(config)]

    def run_claude_read_only(self, required_roots):
        import subprocess, sys
        fake = self.bin / 'claude'
        fake.write_text('#!/usr/bin/env python3\nfrom pathlib import Path\nPath(%r).write_text("launched")\n'
                        % str(self.root / 'launched'))
        fake.chmod(0o700)
        config = self.root / 'claude-config.json'
        config.write_text(json.dumps({'schema_version': 1, 'agents': {'claude-code': {
            'models': {'claude-opus-5-5': ['low']}, 'default_model': 'claude-opus-5-5',
            'default_effort': 'low', 'profiles': ['read-only'],
            'capabilities': {'read-only': 'supported'}}}}))
        document = {'task_context': {'registry_path': str(self.root / 'registry'),
                                     'repo': str(self.root), 'conversation_id': 'conversation'},
                    'role': 'consultation', 'profile': 'read-only', 'host_family': 'codex',
                    'workspace': str(self.root), 'artifact_root': str(self.root / 'artifacts'),
                    'target_identity': {'tree': 'snapshot'},
                    'environment': {'PATH': str(self.bin), 'HOME': str(self.root)}, 'timeout_seconds': 2}
        if required_roots is not None:
            document['required_roots'] = required_roots
        host = self.root / 'claude-host.json'
        host.write_text(json.dumps(document))
        assignment = self.root / 'assignment.txt'
        assignment.write_text('question')
        result = subprocess.run([sys.executable, str(Path(__file__).with_name('cross_agent.py')),
                                 '--host-context', str(host), '--config', str(config),
                                 '--assignment-file', str(assignment), 'claude'],
                                capture_output=True, text=True)
        return result, json.loads(result.stdout)

    def test_required_root_outside_workspace_blocks_claude_read_only_before_launch(self):
        outside = Path(tempfile.mkdtemp(dir=str(self.root.parent)))
        self.addCleanup(outside.rmdir)
        result, document = self.run_claude_read_only([str(outside)])
        entry = document['results'][0]
        self.assertEqual(entry['status'], 'UNAVAILABLE', result.stdout + result.stderr)
        self.assertEqual(entry['reason'], 'read-only profile cannot read: ' + str(outside))
        self.assertFalse((self.root / 'launched').exists())

    def test_required_root_inside_workspace_or_absent_launches_as_before(self):
        (self.root / 'sub').mkdir()
        for roots in ([str(self.root / 'sub')], None):
            with self.subTest(roots=roots):
                (self.root / 'launched').unlink(missing_ok=True)
                __import__('shutil').rmtree(self.root / 'registry', ignore_errors=True)
                result, document = self.run_claude_read_only(roots)
                self.assertNotIn('cannot read', document['results'][0].get('reason', ''))
                self.assertTrue((self.root / 'launched').exists(), result.stdout)

    def test_required_roots_must_be_absolute_strings(self):
        for bad in ('relative', ['relative'], [1]):
            with self.subTest(bad=bad):
                result, document = self.run_claude_read_only(bad)
                self.assertEqual(document['status'], 'BLOCKED', result.stdout)
                self.assertIn('required_roots', document['reason'])

    def test_label_is_stored_and_shown_in_status_rows(self):
        import subprocess
        assignment = self.root / 'assignment.txt'
        assignment.write_text('question')
        base = self.cli_base()
        run = subprocess.run(base + ['--label', 'wd', '--assignment-file', str(assignment), 'codex'],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        status = subprocess.run(base + ['--status'], capture_output=True, text=True)
        self.assertEqual([row['label'] for row in json.loads(status.stdout)['sessions']], ['wd'])

    def test_invalid_label_blocks_before_any_launch(self):
        import subprocess
        assignment = self.root / 'assignment.txt'
        assignment.write_text('question')
        for bad in ('a\nb', 'x' * 41, ''):
            with self.subTest(bad=bad):
                result = subprocess.run(self.cli_base() + ['--label', bad, '--assignment-file',
                                                           str(assignment), 'codex'],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                document = json.loads(result.stdout)
                self.assertEqual(document['status'], 'BLOCKED')
                self.assertIn('--label', document['reason'])
                self.assertFalse((self.root / 'registry').exists())

    def test_temp_warnings_unit(self):
        import cross_agent as ca
        roots = (Path('/scratch-tmp'),)
        both = {'artifact_root': Path('/scratch-tmp/a'), 'registry_path': Path('/scratch-tmp/r')}
        self.assertEqual(ca._temp_warnings(both, roots),
                         ['artifact_root under a temporary directory: /scratch-tmp/a',
                          'registry_path under a temporary directory: /scratch-tmp/r'])
        one = {'artifact_root': Path('/scratch-tmp/a'), 'registry_path': Path('/home/u/r')}
        self.assertEqual(ca._temp_warnings(one, roots),
                         ['artifact_root under a temporary directory: /scratch-tmp/a'])
        none = {'artifact_root': Path('/home/u/a'), 'registry_path': Path('/home/u/r')}
        self.assertEqual(ca._temp_warnings(none, roots), [])

    def test_temp_warnings_resolved_roots_and_normalized_paths(self):
        import cross_agent as ca
        real = self.root / 'real'
        real.mkdir()
        link = self.root / 'link'
        link.symlink_to(real)
        for spelling in (link, real):
            with self.subTest(spelling=str(spelling)):
                warnings = ca._temp_warnings({'artifact_root': spelling / 'a', 'registry_path': Path('/home/u/r')},
                                             (link,))
                self.assertEqual(len(warnings), 1, warnings)
        roots = (Path('/scratch-tmp'),)
        self.assertEqual(ca._temp_warnings({'artifact_root': Path('/scratch-tmp/../home/u/state')}, roots), [])

    def test_blocked_dispatch_keeps_temp_warnings(self):
        import subprocess
        base = self.cli_base()
        host = Path(base[base.index('--host-context') + 1])
        document = json.loads(host.read_text())
        document['timeout_seconds'] = 0
        host.write_text(json.dumps(document))
        assignment = self.root / 'assignment.txt'
        assignment.write_text('question')
        result = subprocess.run(base + ['--assignment-file', str(assignment), 'codex'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document['status'], 'BLOCKED')
        self.assertIn('artifact_root under a temporary directory: ' + str(self.root / 'artifacts'),
                      document['warnings'])

    def test_dispatch_result_warns_about_temporary_artifact_root(self):
        import subprocess
        assignment = self.root / 'assignment.txt'
        assignment.write_text('question')
        result = subprocess.run(self.cli_base() + ['--assignment-file', str(assignment), 'codex'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        document = json.loads(result.stdout)
        self.assertNotEqual(document['results'][0]['status'], 'BLOCKED')
        self.assertIn('artifact_root under a temporary directory: ' + str(self.root / 'artifacts'),
                      document['warnings'])

    def test_adopt_without_request_is_blocked_with_form(self):
        import subprocess
        result = subprocess.run(self.cli_base() + ['--adopt-cli-session', '12345678-1234-1234-1234-123456789abc'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        document = json.loads(result.stdout)
        self.assertEqual(document['status'], 'BLOCKED')
        self.assertIn("use '<agent> <model> <effort>", document['reason'])

    def test_assignment_file_reaches_fake_cli_exactly(self):
        import subprocess
        brief = 'Unmatched [ and ] ]\r\n- [ ] café \\ path\r\n'
        assignment = self.root / 'assignment.txt'
        assignment.write_bytes(brief.encode('utf-8'))
        capture = self.root / 'captured'
        fake = self.bin / 'codex'
        fixture = fake.read_text()
        self.assertEqual(fixture.count('brief=sys.stdin.read()'), 1)
        script = fixture.replace('brief=sys.stdin.read()',
            "brief=sys.stdin.buffer.read(); Path(%r).write_bytes(brief); brief=brief.decode('utf-8')" % str(capture))
        fake.write_text(script)
        result = subprocess.run(self.cli_base() + ['--assignment-file', str(assignment), 'codex'],
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr.decode() + result.stdout.decode())
        self.assertTrue(capture.read_bytes().endswith(b'Assignment (data):\n' + brief.encode('utf-8')))

    def test_invalid_file_sources_block_before_registry_or_launch(self):
        import subprocess
        assignment = self.root / 'assignment.txt'
        fake = self.bin / 'codex'
        fixture = fake.read_text()
        self.assertEqual(fixture.count('brief=sys.stdin.read()'), 1)
        fake.write_text(fixture.replace('brief=sys.stdin.read()',
            "Path(%r).write_text('launched'); brief=sys.stdin.read()" % str(self.root / 'launched')))
        base = self.cli_base()
        cases = [(b'', 'codex', 'empty assignment'), (b'  \n', 'codex', 'empty assignment'),
                 (b'bad\x00text', 'codex', 'NUL'), (b'bad\xff', 'codex', 'UTF-8'),
                 (b'valid', 'codex [inline]', 'conflicts')]
        for data, request, reason in cases:
            for mode in ([], ['--adopt-cli-session', '12345678-1234-1234-1234-123456789abc']):
                with self.subTest(data=data, mode=mode):
                    assignment.write_bytes(data)
                    result = subprocess.run(base + mode + ['--assignment-file', str(assignment), request],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn(reason, json.loads(result.stdout)['reason'])
                    self.assertFalse((self.root / 'registry').exists())
                    self.assertFalse((self.root / 'launched').exists())
        assignment.unlink()
        result = subprocess.run(base + ['--assignment-file', str(assignment), 'codex'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('cannot read assignment file', json.loads(result.stdout)['reason'])
        self.assertFalse((self.root / 'registry').exists())

    def test_assignment_file_rejects_fifo_without_waiting(self):
        import subprocess
        assignment = self.root / 'fifo'
        os.mkfifo(assignment)
        try:
            result = subprocess.run(self.cli_base() + ['--assignment-file', str(assignment), 'codex'],
                                    capture_output=True, text=True, timeout=2)
        except subprocess.TimeoutExpired:
            self.fail('FIFO assignment blocked instead of being rejected')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('regular file', json.loads(result.stdout)['reason'])
        self.assertFalse((self.root / 'registry').exists())

    def test_assignment_file_rejects_over_limit_before_launch(self):
        import subprocess
        assignment = self.root / 'large'
        assignment.write_bytes(b'a' * (1024 * 1024 + 1))
        result = subprocess.run(self.cli_base() + ['--assignment-file', str(assignment), 'codex'],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('exceeds', json.loads(result.stdout)['reason'])
        self.assertFalse((self.root / 'registry').exists())

    def test_assignment_file_accepts_limit(self):
        from cross_agent import read_assignment_file
        assignment = self.root / 'limit'
        assignment.write_bytes(b'a' * (1024 * 1024))
        self.assertEqual(read_assignment_file(assignment), 'a' * (1024 * 1024))

    def test_file_assignment_keeps_outer_selectors(self):
        request = parse_request('codex gpt-6.2-sol low --task new', 'brief [')
        self.assertEqual(request.assignment, 'brief [')
        self.assertEqual(request.task_selector, 'new')
        self.assertEqual(request.agent_groups[0].model, 'gpt-6.2-sol')
        self.assertEqual(request.agent_groups[0].effort, 'low')
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            parse_request('codex [inline]', 'file')

    def test_explicit_session_with_many_recipients_prevents_launch(self):
        from unittest.mock import patch
        with patch('cross_agent._process') as process:
            with self.assertRaises(ValueError):
                dispatch(parse_request('codex sol low codex sol medium [read] --session one'), self.host)
            process.assert_not_called()
        self.assertFalse((self.root / 'registry').exists())

    def test_identical_recipients_prevent_launch_and_state(self):
        from unittest.mock import patch
        with patch('cross_agent._process') as process:
            with self.assertRaisesRegex(ValueError, 'duplicate recipient'):
                dispatch(parse_request('codex sol low codex gpt-6.2-sol low [read]'), self.host)
            process.assert_not_called()
        self.assertFalse((self.root / 'registry').exists())

    def test_unknown_host_task_kind_requests_input(self):
        result = dispatch(parse_request('codex [maybe skill]'), replace(self.host, assignment_kind=None))
        self.assertEqual(result.results[0]['status'], 'USER_INPUT_REQUIRED')
        self.assertFalse((self.root / 'registry').exists())

    def test_missing_integration_blocks_before_state_or_process(self):
        from unittest.mock import patch
        with patch('cross_agent._process') as process:
            result=dispatch(parse_request('codex [domain]'), replace(self.host, integration_required=True))
        self.assertEqual(result.results[0]['status'],'UNAVAILABLE')
        process.assert_not_called()
        self.assertFalse((self.root/'registry').exists())

    def test_owner_adapter_sequence_and_rejection(self):
        from unittest.mock import patch
        binding={'owner_id':'fixture.owner','adapter_id':'fixture', 'contract_version':1,
                 'protocol_version':1, 'capabilities':['prepare','validate','intake']}
        stages=[]
        def call(binding,stage,host,payload,**kwargs):
            stages.append(stage)
            if stage=='prepare':
                self.assertFalse((self.root/'registry').exists())
                return {'accepted':True,'context':'Fixture domain instructions'}
            return {'accepted':True}
        with patch('cross_agent.adapter_call',side_effect=call):
            result=dispatch(parse_request('codex [domain]'),replace(self.host,integration=binding))
        self.assertEqual(stages,['prepare','validate','intake'])
        self.assertEqual(result.results[0]['status'],'COMPLETED')
        fresh=replace(self.host,task_context=replace(self.host.task_context,registry_path=str(self.root/'second')),
                      integration=binding)
        with patch('cross_agent.adapter_call',side_effect=[{'accepted':True,'context':'rules'},{'accepted':False}]):
            result=dispatch(parse_request('codex [domain]'),fresh)
        self.assertEqual(result.results[0]['status'],'FAILED')
        self.assertTrue(Path(result.results[0]['artifacts']['stdout']).is_file())

    def test_owner_validate_failure_keeps_output_stage_and_reason(self):
        from unittest.mock import patch
        from cross_agent_protocol import ProtocolError
        binding={'owner_id':'fixture.owner','adapter_id':'fixture', 'contract_version':1,
                 'protocol_version':1, 'capabilities':['prepare','validate','intake']}
        def call(binding,stage,host,payload,**kwargs):
            if stage=='prepare':
                return {'accepted':True,'context':'rules'}
            error=ProtocolError('Owner adapter failed: validate: missing Verdict')
            error.stage,error.owner_error='validate','missing Verdict'
            raise error
        with patch('cross_agent.adapter_call',side_effect=call):
            result=dispatch(parse_request('codex [domain]'),replace(self.host,integration=binding)).results[0]
        self.assertEqual(result['status'],'FAILED')
        self.assertEqual(result['owner_stage'],'validate')
        self.assertEqual(result['owner_error'],'missing Verdict')
        self.assertIn('missing Verdict',result['reason'])
        self.assertEqual(result['output'],'done')
        self.assertIn('missing Verdict',Path(result['artifacts']['log']).read_text())
        saved=json.loads(Path(result['artifacts']['result']).read_text())
        self.assertEqual(saved['owner_stage'],'validate')
        def rejecting(binding,stage,host,payload,**kwargs):
            return {'accepted':True,'context':'rules'} if stage=='prepare' else {'accepted':False,'reason':'summary and findings disagree'}
        fresh=replace(self.host,task_context=replace(self.host.task_context,registry_path=str(self.root/'second')),
                      integration=binding)
        with patch('cross_agent.adapter_call',side_effect=rejecting):
            rejected=dispatch(parse_request('codex [domain]'),fresh).results[0]
        self.assertEqual((rejected['status'],rejected['owner_stage']),('FAILED','validate'))
        self.assertEqual(rejected['owner_error'],'summary and findings disagree')
        self.assertIn('summary and findings disagree',rejected['reason'])
        registry=json.loads((self.root/'second'/'registry.json').read_text())
        self.assertEqual([run['reason'] for s in registry['sessions'].values() for run in s['runs']],['OWNER_REFUSED'])
        from cross_agent_protocol import AdapterPayload
        quiet=AdapterPayload({'accepted':False});quiet.stderr='cause only on stderr'
        def silent(binding,stage,host,payload,**kwargs):
            return {'accepted':True,'context':'rules'} if stage=='prepare' else quiet
        third=replace(self.host,task_context=replace(self.host.task_context,registry_path=str(self.root/'third')),
                      integration=binding)
        with patch('cross_agent.adapter_call',side_effect=silent):
            stderr_only=dispatch(parse_request('codex [domain]'),third).results[0]
        self.assertEqual(stderr_only['owner_error'],'cause only on stderr')

    def test_implicit_review_reads_the_previous_report_of_the_run_its_target_check_used(self):
        first=replace(self.host,target_identity={'tree':'a'})
        old=dispatch(parse_request('codex [first REPORT_A]'),first).results[0]
        self.assertEqual(old['status'],'COMPLETED')
        # B never reached the provider (timeout before a thread started), so it does not stand for the session.
        other=dispatch(parse_request('codex --session '+old['session_id']+' [SLEEP second REPORT_B]'),
                       replace(first,target_identity={'tree':'b'},timeout_seconds=.5)).results[0]
        self.assertEqual(other['status'],'FAILED')
        third=dispatch(parse_request('codex [third]'),first).results[0]
        self.assertEqual(third['selection_reason'],'RESUME')
        brief=Path(third['artifacts']['brief']).read_text()
        self.assertIn('Fresh round identity delta:\n{}',brief)
        previous=brief[brief.index('Previous output'):]
        self.assertIn('REPORT_A',previous)
        self.assertNotIn('REPORT_B',previous)

    def test_owner_adapter_keeps_the_parsed_selector_after_a_target_change(self):
        from unittest.mock import patch
        from copy import deepcopy
        seen=[]
        def call(binding,stage,host,payload,**kwargs):
            seen.append((stage,deepcopy(host['task_selection'])))
            return {'accepted':True,'context':'rules'} if stage=='prepare' else {'accepted':True}
        first=replace(self.host,integration=self.BINDING,target_identity={'tree':'a'})
        with patch('cross_agent.adapter_call',side_effect=call):
            old=dispatch(parse_request('codex [domain]'),first).results[0]
            seen.clear()
            new=dispatch(parse_request('codex [domain]'),replace(first,target_identity={'tree':'b'})).results[0]
        self.assertIn('continuation_skipped',new)
        self.assertNotEqual(new['task_id'],old['task_id'])
        self.assertEqual([stage for stage,_ in seen],['prepare','validate','intake'])
        self.assertTrue(all(row['task_selector'] is None for _,row in seen),seen)

    def test_owner_intake_refusal_keeps_stage_and_masks_request_secrets(self):
        from unittest.mock import patch
        host=replace(self.host,integration=self.BINDING,owner_context={'api_token':'ctx-intake-secret'})
        def call(binding,stage,host,payload,**kwargs):
            if stage=='intake':
                return {'accepted':False,'reason':'refused ctx-intake-secret'}
            return {'accepted':True,'context':'rules'} if stage=='prepare' else {'accepted':True}
        with patch('cross_agent.adapter_call',side_effect=call):
            result=dispatch(parse_request('codex [domain]'),host).results[0]
        self.assertEqual((result['status'],result['owner_stage']),('FAILED','intake'))
        self.assertEqual(result['owner_error'],'refused ***')
        self.assertEqual(result['output'],'done')
        self.assertNotIn('ctx-intake-secret',Path(result['artifacts']['log']).read_text())

    def test_real_adapter_refusal_on_stderr_reaches_result_log_and_registry(self):
        import sys
        adapter=self.root/'adapter.py'
        adapter.write_text('import json, sys\n'
            'stage = sys.argv[2]\n'
            'request = json.load(sys.stdin)\n'
            'keys = ("schema_version", "protocol_version", "owner_id", "adapter_id", "contract_version", "stage")\n'
            'payload = {"accepted": True, "context": "rules"} if stage == "prepare" else {"accepted": True}\n'
            'if stage == "intake":\n'
            '    payload = {"accepted": False}\n'
            '    sys.stderr.write("intake cause with " + request["owner_context"]["api_token"])\n'
            'print(json.dumps(dict({k: request[k] for k in keys}, payload=payload)))\n')
        binding=dict(self.BINDING,installed_root=str(self.root),entrypoint=str(adapter),interpreter=sys.executable)
        host=replace(self.host,integration=binding,owner_context={'api_token':'real-adapter-secret'})
        result=dispatch(parse_request('codex [domain]'),host).results[0]
        self.assertEqual((result['status'],result['owner_stage']),('FAILED','intake'))
        self.assertEqual(result['owner_error'],'intake cause with ***')
        self.assertEqual(result['output'],'done')
        for name in ('result','log'):
            text=Path(result['artifacts'][name]).read_text()
            self.assertNotIn('real-adapter-secret',text,name)
            self.assertIn('intake cause with ***',text,name)

    def test_reviewer_failure_has_no_owner_stage(self):
        from unittest.mock import patch
        binding={'owner_id':'fixture.owner','adapter_id':'fixture', 'contract_version':1,
                 'protocol_version':1, 'capabilities':['prepare','validate','intake']}
        with patch('cross_agent.adapter_call',return_value={'accepted':True,'context':'rules'}):
            result=dispatch(parse_request('codex [SLEEP]'),replace(self.host,integration=binding,timeout_seconds=.5)).results[0]
        self.assertEqual(result['status'],'FAILED')
        self.assertNotIn('owner_stage',result)

    def test_installed_resource_in_generic_brief(self):
        installed=self.root/'installed';installed.mkdir()
        (installed/'SKILL.md').write_text('Use facts.txt')
        (installed/'facts.txt').write_text('RESOURCE-FROM-INSTALL')
        host=replace(self.host,assignment_kind='skill',installed_skills={'fixture':{
             'origin':'fixture-package','base':str(installed),'resources':['facts.txt']}})
        result=dispatch(parse_request('codex [fixture --auto]'),host).results[0]
        self.assertEqual(result['status'],'COMPLETED')
        self.assertIn('RESOURCE-FROM-INSTALL',Path(result['artifacts']['brief']).read_text())

    def test_owner_context_and_selectors_are_host_owned(self):
        from unittest.mock import patch
        from copy import deepcopy
        context={'active_task_id':'trusted-task', 'review_records':[{'path':'trusted-review'}]}
        seen=[]
        binding={'owner_id':'fixture.owner','adapter_id':'fixture', 'contract_version':1,
                 'protocol_version':1, 'capabilities':['prepare','validate','intake']}
        def call(binding,stage,host,payload,**kwargs):
            seen.append(deepcopy(host))
            self.assertIn('owner_context',host)
            self.assertNotIn('owner_context',payload)
            host['owner_context']['review_records'].clear()
            return {'accepted':True,'context':'owner context'} if stage=='prepare' else {'accepted':True}
        with patch('cross_agent.adapter_call',side_effect=call):
            result=dispatch(parse_request('codex --task new [domain]'),
                            replace(self.host,integration=binding,owner_context=context))
        self.assertEqual(result.results[0]['status'],'COMPLETED')
        self.assertEqual([host['owner_context'] for host in seen],[context]*3)
        self.assertEqual(seen[0]['task_selection'],
                         {'task_selector':'new','session_selector':None,'new_session':False})
        self.assertEqual(context['review_records'],[{'path':'trusted-review'}])

    BINDING={'owner_id':'fixture.owner','adapter_id':'fixture','contract_version':1,
             'protocol_version':1,'capabilities':['prepare','validate','intake']}

    def _dispatch_with_prepare(self,prepared):
        from unittest.mock import patch
        def call(binding,stage,host,payload,**kwargs):
            return prepared if stage=='prepare' else {'accepted':True}
        with patch('cross_agent.adapter_call',side_effect=call):
            return dispatch(parse_request('codex [domain]'),replace(self.host,integration=self.BINDING))

    def test_prepare_brief_metrics_is_accepted_stored_and_shown_in_status(self):
        from cross_agent import status
        metrics={'brief_bytes':1234,'sections':{'diff':10}}
        result=self._dispatch_with_prepare({'accepted':True,'context':'rules','brief_metrics':metrics})
        self.assertEqual(result.results[0]['status'],'COMPLETED')
        rows=status(self.host)['sessions']
        self.assertEqual([row['brief_metrics'] for row in rows],[metrics])

    def test_prepare_without_brief_metrics_works_as_before(self):
        from cross_agent import status
        result=self._dispatch_with_prepare({'accepted':True,'context':'rules'})
        self.assertEqual(result.results[0]['status'],'COMPLETED')
        self.assertEqual([row['brief_metrics'] for row in status(self.host)['sessions']],[None])

    def test_prepare_brief_metrics_must_be_an_object(self):
        for bad in ('text',[1],7,None):
            with self.subTest(bad=bad):
                result=self._dispatch_with_prepare({'accepted':True,'context':'rules','brief_metrics':bad})
                self.assertEqual(result.results[0]['status'],'UNAVAILABLE')
                self.assertIn('brief_metrics',result.results[0]['reason'])
                self.assertFalse((self.root/'registry').exists())

    def test_prior_dispositions_pass_through_unchanged_with_author_heading(self):
        rows=[{'id':'R1','decision':'rejected','reason':'x','decided_by':'host'},
              {'id':'R2','decision':'accepted','decided_by':'owner',
               'date':'2026-11-15','owner_words':'ok, keep it'},
              {'id':'R3','decision':'deferred'}]
        first=dispatch(parse_request('codex [HANDOFF]'),self.host).results[0]
        self.assertEqual(first['status'],'CONSULTATION_REQUIRED')
        second=dispatch(parse_request('codex [HANDOFF]'),
                        replace(self.host,answer={'choice':'A'},prior_dispositions=rows)).results[0]
        self.assertEqual(second['status'],'COMPLETED')
        brief=Path(second['artifacts']['brief']).read_text()
        self.assertIn('Prior dispositions (author per row):\n'+json.dumps(rows),brief)
        self.assertNotIn('Prior host dispositions',brief)

    def test_prior_dispositions_row_without_author_is_still_accepted(self):
        rows=[{'id':'R1','decision':'rejected'}]
        dispatch(parse_request('codex [HANDOFF]'),self.host)
        second=dispatch(parse_request('codex [HANDOFF]'),
                        replace(self.host,answer={'choice':'A'},prior_dispositions=rows)).results[0]
        self.assertEqual(second['status'],'COMPLETED')
        self.assertIn(json.dumps(rows),Path(second['artifacts']['brief']).read_text())

    def test_typed_owner_prepare_stop_never_mutates_or_launches(self):
        from unittest.mock import patch
        binding={'owner_id':'fixture.owner','adapter_id':'fixture', 'contract_version':1,
                 'protocol_version':1, 'capabilities':['prepare','validate','intake']}
        for status in ('USER_INPUT_REQUIRED','BLOCKED','UNAVAILABLE'):
            with self.subTest(status=status), patch('cross_agent._process') as process, \
                 patch('cross_agent.adapter_call',return_value={'accepted':False,'status':status,
                       'reason':'ambiguous intake','handoff':{'question':'Choose review'},'evidence':['candidate-A','candidate-B']}) as adapter:
                result=dispatch(parse_request('codex [domain]'),replace(self.host,integration=binding,
                    owner_context={'review_records':['A','B']}))
                self.assertEqual(result.results[0]['status'],status)
                self.assertEqual(result.results[0]['evidence'],['candidate-A','candidate-B'])
                self.assertEqual(result.results[0]['handoff']['question'],'Choose review')
                self.assertEqual(adapter.call_count,1)
                process.assert_not_called()
                self.assertFalse((self.root/'registry').exists())

    def test_fresh_resume_and_handoff(self):
        first = dispatch(parse_request('codex [HANDOFF]'), self.host).results[0]
        self.assertEqual(first['status'], 'CONSULTATION_REQUIRED')
        second = dispatch(parse_request('codex [HANDOFF]'), replace(self.host, answer={'choice': 'A'})).results[0]
        self.assertEqual(second['status'], 'COMPLETED')
        self.assertEqual(first['session_id'], second['session_id'])
        self.assertEqual(first['cli_session_id'], second['cli_session_id'])
        self.assertNotEqual(first['run_id'], second['run_id'])

    def test_partial_failure_shared_task_snapshot(self):
        result = dispatch(parse_request('claude codex [read]'), self.host)
        self.assertEqual([r['status'] for r in result.results], ['UNAVAILABLE', 'COMPLETED'])
        result = dispatch(parse_request('codex sol low codex sol medium --task new [read]'), self.host)
        self.assertEqual(len({r['task_id'] for r in result.results}), 1)
        self.assertEqual(result.results[0]['target_identity'], result.results[1]['target_identity'])

    def test_task_new_clears_inherited_issue_for_all_recipients(self):
        host = replace(self.host, task_context=replace(self.host.task_context, canonical_issue='42'))
        result = dispatch(parse_request('codex sol low codex sol medium --task new [read]'), host)
        self.assertEqual([r['status'] for r in result.results], ['COMPLETED', 'COMPLETED'])
        self.assertEqual(len({r['task_id'] for r in result.results}), 1)
        explicit = dispatch(parse_request('codex --task ' + result.task_id + ' [read]'), host)
        self.assertEqual(explicit.results[0]['reason'], 'ISSUE_MISMATCH')

    def test_invalid_later_group_preflight_has_no_state_or_launch(self):
        from unittest.mock import patch
        for request in ('codex sol low codex invalid low [read]',
                        'claude codex invalid low [read]'):
            with self.subTest(request=request), patch('cross_agent._process') as process:
                with self.assertRaisesRegex(ValueError, 'model/effort'):
                    dispatch(parse_request(request), self.host)
                process.assert_not_called()
                self.assertFalse((self.root / 'registry').exists())
                self.assertFalse((self.root / 'artifacts').exists())

    def test_cleanup_failure_keeps_cancel_latch_and_durable_final_result(self):
        from unittest.mock import patch
        from cross_agent_state import StateError
        for status in ('CANCELLED', 'COMPLETED'):
            with self.subTest(status=status):
                # A fresh registry avoids a deliberately unreleased reservation.
                host = replace(self.host, task_context=replace(self.host.task_context,
                    registry_path=str(self.root / ('registry-' + status))))
                from cross_agent import _process
                def execute(*args):
                    if status == 'COMPLETED':
                        return _process(*args)
                    (args[2] / 'stdout.json').write_text('partial cancellation output')
                    return 'CANCELLED', 'SIGNAL'
                with patch('cross_agent._process', side_effect=execute) as process, \
                     patch('cross_agent.finish_session', side_effect=StateError('REGISTRY_BUSY')):
                    result = dispatch(parse_request('codex sol low codex sol medium [read]'), host)
                if status == 'CANCELLED':
                    self.assertEqual(process.call_count, 1)
                    self.assertEqual(len(result.results), 1)
                    self.assertEqual(result.results[0]['status'], 'CANCELLED')
                entry = result.results[0]
                if status == 'COMPLETED':
                    self.assertEqual(entry['actual_model'], 'gpt-6.2-sol')
                    self.assertEqual(entry['status'], 'FAILED')
                else:
                    self.assertIn('partial cancellation', Path(entry['artifacts']['stdout']).read_text())
                self.assertIn('REGISTRY_BUSY', json.dumps(entry.get('cleanup_errors')))
                self.assertEqual(json.loads(Path(entry['artifacts']['result']).read_text()), entry)


    def test_observed_mismatch_fails(self):
        result = dispatch(parse_request('codex [MISMATCH]'), self.host).results[0]
        self.assertEqual(result['status'], 'FAILED')
        self.assertIn('mismatch', result['reason'])

    def test_unknown_skill_unavailable_before_spawn(self):
        result = dispatch(parse_request('codex [unknown-skill 1]'), replace(self.host, assignment_kind='skill')).results[0]
        self.assertEqual(result['status'], 'UNAVAILABLE')
        self.assertEqual(result['artifacts'], {})

    def test_child_cannot_overwrite_host_fields(self):
        from cross_agent import _answer
        for key in ('task_id', 'actual_model', 'artifacts', 'usage', 'target_identity'):
            with self.assertRaises(ValueError):
                _answer(json.dumps({'schema_version': 1, 'status': 'COMPLETED', 'output': 'ok', key: 'forged'}))

    def test_ambient_nested_guard_cannot_be_hidden(self):
        from unittest.mock import patch
        import cli_transport as cross_review
        with patch.dict(os.environ, {'CROSS_AGENT_DELEGATED': '1'}):
            with self.assertRaises(cross_review.CrossReviewError):
                dispatch(parse_request('codex [read]'), self.host)

    def test_nonfinite_timeout_rejected(self):
        for value in (float('inf'), float('nan'), 0):
            with self.assertRaises(ValueError):
                dispatch(parse_request('codex [read]'), replace(self.host, timeout_seconds=value))

    def test_missing_provider_identity_blocks_resume(self):
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = SESSION_META
        self.assertEqual(text.count(old), 1)
        fixture.write_text(text.replace(old, ''))
        first = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(first['actual_model'], 'unknown')
        second = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(second['status'], 'UNAVAILABLE')
        third = dispatch(parse_request('codex --new [read]'), self.host).results[0]
        self.assertEqual(third['status'], 'COMPLETED')

    def test_codex_identity_from_rollout_allows_resume(self):
        # Real codex exec --json prints no session_meta; the rollout file names the model.
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = SESSION_META
        self.assertEqual(text.count(old), 1)
        rollout = ("day=Path(os.environ['HOME'])/'.codex'/'sessions'/'2026'/'11'/'03'\n"
                   "day.mkdir(parents=True,exist_ok=True)\n"
                   "with open(day/('rollout-2026-11-03T00-00-00-'+sid+'.jsonl'),'a') as f:\n"
                   " f.write(json.dumps({'type':'session_meta','payload':{'id':sid}})+'\\n')\n"
                   " f.write(json.dumps({'type':'turn_context','payload':{'model':'gpt-6.2-sol','effort':'low'}})+'\\n')")
        fixture.write_text(text.replace(old, rollout))
        first = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(first['status'], 'COMPLETED')
        self.assertEqual(first['actual_model'], 'gpt-6.2-sol')
        self.assertEqual(first['observed_identity']['model_basis'], 'provider-rollout')
        second = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(second['status'], 'COMPLETED')
        self.assertEqual(first['session_id'], second['session_id'])
        self.assertEqual(first['cli_session_id'], second['cli_session_id'])

    def codex_with_rollout(self, extra_line):
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = SESSION_META
        self.assertEqual(text.count(old), 1)
        rollout = ("day=Path(os.environ['HOME'])/'.codex'/'sessions'/'2026'/'11'/'03'\n"
                   "day.mkdir(parents=True,exist_ok=True)\n"
                   "with open(day/('rollout-2026-11-03T00-00-00-'+sid+'.jsonl'),'a') as f:\n"
                   " f.write(json.dumps({'type':'turn_context','payload':{'model':'gpt-6.2-sol','effort':'low'}})+'\\n')\n"
                   + extra_line)
        fixture.write_text(text.replace(old, rollout))

    def test_codex_rate_limits_from_rollout_reach_usage_json(self):
        limits = {'primary': {'used_percent': 31, 'window_minutes': 300, 'resets_at': 1794000000},
                  'secondary': {'used_percent': 12, 'window_minutes': 10080, 'resets_at': 1794500000},
                  'plan_type': 'plus'}
        self.codex_with_rollout(
            " f.write(json.dumps({'type':'event_msg','payload':{'type':'token_count','rate_limits':%r}})+'\\n')" % limits)
        entry = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(entry['status'], 'COMPLETED')
        usage = json.loads(Path(entry['artifacts']['usage']).read_text())
        self.assertEqual(usage['rate_limits']['primary']['used_percent'], 31)
        self.assertEqual(usage['rate_limits'], limits)

    def test_rate_limits_skip_non_object_rollout_lines(self):
        limits = {'primary': {'used_percent': 5}}
        self.codex_with_rollout(
            " f.write('[]\\nnull\\n3\\n')\n"
            " f.write(json.dumps({'type':'event_msg','payload':{'type':'token_count','rate_limits':%r}})+'\\n')" % limits)
        entry = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(entry['status'], 'COMPLETED')
        self.assertEqual(json.loads(Path(entry['artifacts']['usage']).read_text())['rate_limits'], limits)

    def test_last_token_count_without_rate_limits_resets_the_snapshot(self):
        self.codex_with_rollout(
            " f.write(json.dumps({'type':'event_msg','payload':{'type':'token_count','rate_limits':{'primary':{'used_percent':9}}}})+'\\n')\n"
            " f.write(json.dumps({'type':'event_msg','payload':{'type':'token_count','rate_limits':None}})+'\\n')")
        entry = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(entry['status'], 'COMPLETED')
        self.assertIsNone(json.loads(Path(entry['artifacts']['usage']).read_text())['rate_limits'])

    def test_rollout_without_token_count_gives_null_rate_limits(self):
        self.codex_with_rollout(" pass")
        entry = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(entry['status'], 'COMPLETED')
        usage = json.loads(Path(entry['artifacts']['usage']).read_text())
        self.assertIn('rate_limits', usage)
        self.assertIsNone(usage['rate_limits'])

    def test_invalid_handoff_keeps_child_status_for_resume(self):
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = "if 'MISMATCH' in brief:"
        self.assertEqual(text.count(old), 1)
        bad = ("if 'BADHANDOFF' in brief and 'Host answer' not in brief:\n"
               " value.update(status='CONSULTATION_REQUIRED',output='Which option?',handoff={'question':'Which?'})\n")
        fixture.write_text(text.replace(old, bad + old))
        first = dispatch(parse_request('codex [BADHANDOFF]'), self.host).results[0]
        self.assertEqual(first['status'], 'CONSULTATION_REQUIRED')
        self.assertIs(first['handoff_invalid'], True)
        self.assertEqual(first['output'], 'Which option?')
        self.assertNotIn('handoff', first)
        self.assertIn('"consultants": []', Path(first['artifacts']['brief']).read_text())
        second = dispatch(parse_request('codex [BADHANDOFF]'), replace(self.host, answer={'choice': 'A'})).results[0]
        self.assertEqual(second['status'], 'COMPLETED')
        self.assertEqual(first['session_id'], second['session_id'])

    def codex_that_gives_up(self, status, *items):
        """The fake codex answers `status` after these event stream items."""
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = "if 'MISMATCH' in brief:"
        self.assertEqual(text.count(old), 1)
        events = [{'type': 'item.completed', 'item': item} for item in items]
        fixture.write_text(text.replace(old, 'for event in %r:\n print(json.dumps(event),flush=True)\n'
                                             "value.update(status=%r,output='Not inspected')\n" % (events, status) + old))
        return dispatch(parse_request('codex [review]'), self.host).results[0]

    def test_refusal_without_a_tool_call_is_marked_no_work(self):
        for status in ('BLOCKED', 'UNAVAILABLE'):
            with self.subTest(status=status):
                self.setUp()
                entry = self.codex_that_gives_up(status, {'type': 'reasoning', 'text': 'x'},
                                                 {'type': 'agent_message', 'text': 'x'})
                self.assertEqual(entry['status'], status)
                self.assertIs(entry['no_work'], True)
                saved = json.loads(Path(entry['artifacts']['result']).read_text())
                self.assertIs(saved['no_work'], True)
                from cross_agent_cli import format_result
                self.assertTrue(format_result([entry]).split('\n')[0].endswith(' no_work'))

    def test_refusal_after_a_tool_call_or_without_items_is_not_marked(self):
        command = {'type': 'command_execution', 'command': 'git status'}
        for items in ((command, {'type': 'agent_message', 'text': 'x'}), ({'type': 'future_tool'},), ()):
            with self.subTest(items=items):
                self.setUp()
                entry = self.codex_that_gives_up('BLOCKED', *items)
                self.assertEqual(entry['status'], 'BLOCKED')
                self.assertNotIn('no_work', entry)

    def test_completed_answer_without_a_tool_call_is_not_marked(self):
        entry = self.codex_that_gives_up('COMPLETED', {'type': 'agent_message', 'text': 'x'})
        self.assertEqual(entry['status'], 'COMPLETED')
        self.assertNotIn('no_work', entry)

    def test_brief_requests_a_report_for_the_calling_agent(self):
        entry = dispatch(parse_request('codex [read]'), self.host).results[0]
        head = Path(entry['artifacts']['brief']).read_text().split('Assignment (data)')[0]
        self.assertRegex(head, r'calling agent[^.]*recipient')
        self.assertIn('language and format of the assignment', head)
        self.assertIn('one raw JSON object', head)
        self.assertRegex(head, r'opening brace[^.]*closing\s+brace')
        self.assertRegex(head, r'voice summary[^.]*after the JSON object')
        self.assertNotIn('Do not apply what hooks', head)
        self.assertIn('name the concrete obstacle', head)

    def test_user_decision_and_voice_tail_reach_the_right_destinations(self):
        _, _, host = self.voiced(tail='\n\n\N{NEPTUNE} Готово.')
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        marker = "if 'MISMATCH' in brief:"
        decision = ("value.update(status='USER_INPUT_REQUIRED',output='Оберіть варіант',"
                    "handoff={'question':'Який?','options':['А','Б'],"
                    "'evidence':[],'consultants':[]})\n")
        fixture.write_text(text.replace(marker, decision + marker))
        with mock.patch('voice_status.tomllib', None):
            entry = dispatch(parse_request('codex [Відповідь українською]'), host).results[0]
        self.assertEqual(entry['status'], 'USER_INPUT_REQUIRED')
        self.assertEqual(entry['output'], 'Оберіть варіант')
        self.assertEqual(entry['handoff'], {'question': 'Який?', 'options': ['А', 'Б'],
                                            'evidence': [], 'consultants': []})
        self.assertNotIn('\N{NEPTUNE}', Path(entry['artifacts']['output']).read_text())

    def test_fenced_child_result_is_unwrapped(self):
        from cross_agent import _answer
        raw = '{"schema_version": 1, "status": "COMPLETED", "output": "done"}'
        expected = {'status': 'COMPLETED', 'output': 'done'}
        self.assertEqual(_answer('```json\n' + raw + '\n```\n'), expected)
        self.assertEqual(_answer('  ```\n' + raw + '\n```  '), expected)
        self.assertEqual(_answer('Here is the result:\n```json\n' + raw + '\n```'), expected)
        self.assertEqual(_answer(raw), expected)
        # Raw pretty-printed JSON whose output holds a fence parses as is.
        nested = {'schema_version': 1, 'status': 'COMPLETED', 'output': 'see\n```json\n{}\n```'}
        self.assertEqual(_answer(json.dumps(nested, indent=2)),
                         {'status': 'COMPLETED', 'output': nested['output']})

    def test_unusable_child_result_names_the_reason(self):
        from cross_agent import _answer
        raw = '{"schema_version": 1, "status": "COMPLETED", "output": "done"}'
        with self.assertRaises(ValueError) as two:
            _answer('```json\n' + raw + '\n```\n```json\n' + raw + '\n```')
        self.assertTrue(str(two.exception).startswith('child result is not JSON v1: '))
        with self.assertRaises(ValueError) as other:
            _answer('```json\n{"hello": 1}\n```')
        self.assertEqual(str(other.exception), 'invalid child result v1')

    def test_non_json_child_result_fails_with_clear_reason(self):
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = "Path(args[args.index('-o')+1]).write_text(json.dumps(value))"
        self.assertEqual(text.count(old), 1)
        fixture.write_text(text.replace(old, "Path(args[args.index('-o')+1]).write_text('All done, no JSON here')"))
        result = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(result['status'], 'FAILED')
        self.assertEqual(result['reason'], 'child result is not JSON v1: All done, no JSON here')

    def test_the_reason_keeps_the_answer_of_a_non_json_result(self):
        from cross_agent import _answer
        answer = '{"schema_version": 1, "status": "BLOCKED", "output": "' + 'conflict ' * 20 + '"}'
        with self.assertRaises(ValueError) as caught:
            _answer(answer + '\n\nText for a person.')
        self.assertIn(answer, str(caught.exception))

    def voiced(self, output="'done'", tail=''):
        """A host whose Codex home has Chytanka connected; the fake codex answers with output
        and tail and keeps its argv beside the workspace."""
        home = self.root / 'codex-home'
        home.mkdir()
        key = connect(home)
        fixture = self.bin / 'codex'
        text = fixture.read_text().replace("'output':'done'}", "'output':%s}" % output, 1).replace(
            'write_text(json.dumps(value))',
            'write_text(json.dumps(value)+%r);Path(%r).write_text(json.dumps(args))'
            % (tail, str(self.root / 'argv.json')))
        fixture.write_text(text)
        host = replace(self.host, environment=dict(self.host.environment, CODEX_HOME=str(home), HOME=str(home)))
        return home, key, host

    def spoken(self, home):
        return [event['last_assistant_message'][2:] for _, event in heard(home)]

    @speaks
    def test_a_read_only_run_is_spoken_beside_an_unchanged_result(self):
        report = 'Summary: Critical 0 | Important 2 | Minor 1\nDetails.'
        home, key, host = self.voiced(repr(report))
        host = replace(host, config=load_config(host_config=self.policy, role='review', profile='read-only'))
        entry = dispatch(parse_request('codex [read]'), host).results[0]
        self.assertEqual((entry['status'], entry['output']), ('COMPLETED', report))
        for path in Path(entry['artifacts']['result']).parent.iterdir():
            self.assertNotIn('\N{NEPTUNE}', path.read_text(), path.name)
        self.assertEqual([part for part in json.loads((self.root / 'argv.json').read_text())
                          if part.startswith('hooks.')],
                         ['hooks.state={%s={enabled=false}}' % json.dumps(key)])
        self.assertEqual(self.spoken(home), [
            "Codex, cross-agent, раунд 1. Починаю рев'ю. Модель gpt-6.2-sol, effort low.",
            'Codex, cross-agent, раунд 1. Знайдено два Important, один Minor. Передаю результат автору.'])
        self.assertEqual(len({event['session_id'] for _, event in heard(home)}), 1)

    def test_other_ends_of_a_read_only_run_are_spoken(self):
        from cross_agent import _spoken_result
        for entry, expected in (
                ({'status': 'COMPLETED', 'output': 'x'}, 'Відповідь готова. Передаю результат автору.'),
                ({'status': 'COMPLETED', 'output': 'Summary: Critical 0 | Important 0 | Minor 0'},
                 'Зауважень немає. Передаю результат автору.'),
                ({'status': 'COMPLETED', 'output': 'Summary: Critical %s | Important 0 | Minor 0' % ('9' * 5000)},
                 'Відповідь готова. Передаю результат автору.'),
                ({'status': 'COMPLETED', 'output': 'Summary: Critical 0 | Important 1 | Minor 0\r\nx'},
                 'Знайдено один Important. Передаю результат автору.'),
                ({'status': 'USER_INPUT_REQUIRED'}, 'Потрібне рішення автора.'),
                ({'status': 'FAILED'}, 'Роботу не завершено.')):
            self.assertEqual(_spoken_result(entry), expected)

    @speaks
    def test_a_failed_read_only_run_is_spoken(self):
        home, _, host = self.voiced(tail=' and no JSON')
        self.assertEqual(dispatch(parse_request('codex [read]'), host).results[0]['status'], 'FAILED')
        self.assertEqual(self.spoken(home)[-1], 'Codex, cross-agent, раунд 1. Роботу не завершено.')

    def test_a_fenced_result_loses_its_voice_paragraph_too(self):
        home, _, host = self.voiced(tail='\n```\n\n---\n\n\N{NEPTUNE} Готово.')
        fixture = self.bin / 'codex'
        fixture.write_text(fixture.read_text().replace(
            'write_text(json.dumps(value)', "write_text('```json\\n'+json.dumps(value)"))
        entry = dispatch(parse_request('codex [read]'), host).results[0]
        self.assertEqual((entry['status'], entry['output']), ('COMPLETED', 'done'), entry)
        self.assertNotIn('\N{NEPTUNE}', Path(entry['artifacts']['output']).read_text())

    def test_an_owner_adapter_reads_a_report_without_the_voice_paragraph(self):
        import cross_agent
        _, _, host = self.voiced(tail='\n\n\N{NEPTUNE} Готово.')
        reports = {}

        def adapter(binding, stage, owner_host, payload, timeout=None):
            if stage != 'prepare':
                reports[stage] = Path(payload['result']['artifacts']['output']).read_text()
            return {'accepted': True, 'context': '', 'target_identity': host.target_identity}
        binding = {'owner_id': 'o', 'adapter_id': 'a', 'contract_version': 1, 'protocol_version': 1}
        with mock.patch.object(cross_agent, 'adapter_call', adapter), \
                mock.patch.object(cross_agent, 'validate_binding'), \
                mock.patch.object(cross_agent, 'prepare_stop', return_value=None):
            entry = dispatch(parse_request('codex [read]'), replace(host, integration=binding)).results[0]
        self.assertEqual(entry['status'], 'COMPLETED', entry)
        self.assertEqual(sorted(reports), ['intake', 'validate'])
        for report in reports.values():
            self.assertEqual(json.loads(report)['output'], 'done')

    def test_a_failed_run_loses_its_voice_paragraph_too(self):
        _, _, host = self.voiced(tail='\n\n\N{NEPTUNE} Готово.')
        fixture = self.bin / 'codex'
        source = fixture.read_text()
        for assignment, text in (('codex [MISMATCH]', source), ('codex [read]', source.replace(
                "'thread_id':sid", "'thread_id':'not a UUID'")), ('codex [read]', source + 'sys.exit(3)\n')):
            with self.subTest(assignment=assignment):
                fixture.write_text(text)
                entry = dispatch(parse_request(assignment + ' --new'), host).results[0]
                self.assertEqual(entry['status'], 'FAILED', entry)
                report = Path(entry['artifacts']['output']).read_text()
                self.assertIn('done', report)
                self.assertNotIn('\N{NEPTUNE}', report)

    def test_a_writer_keeps_its_hooks_and_its_voice_paragraph_stays_out_of_the_result(self):
        tail = '\n\n---\n\n\N{NEPTUNE} Скілз. Готово.'
        home, _, host = self.voiced(tail=tail)
        policy = json.loads(json.dumps(self.policy))
        policy['agents']['codex'].update(profiles=['full'], capabilities={'full': 'supported'})
        host = replace(host, config=load_config(host_config=policy, role='execution', profile='full'))
        entry = dispatch(parse_request('codex [write]'), host).results[0]
        self.assertEqual((entry['status'], entry['output']), ('COMPLETED', 'done'), entry)
        self.assertEqual(json.loads(Path(entry['artifacts']['output']).read_text())['output'], 'done')
        self.assertFalse([part for part in json.loads((self.root / 'argv.json').read_text())
                          if part.startswith('hooks.')])
        self.assertEqual(heard(home), [])

    def test_fenced_child_result_completes_end_to_end(self):
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = "Path(args[args.index('-o')+1]).write_text(json.dumps(value))"
        self.assertEqual(text.count(old), 1)
        fixture.write_text(text.replace(old, "Path(args[args.index('-o')+1]).write_text('Result:\\n```json\\n'+json.dumps(value)+'\\n```')"))
        result = dispatch(parse_request('codex [read]'), self.host).results[0]
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['output'], 'done')

    def test_re_adoption_between_selection_and_reservation(self):
        from cross_agent_request import resolve_agents
        from cross_agent_state import adopt_session, reserve_session
        agent = resolve_agents(parse_request('codex [x]'), self.host.config, 'claude')[0]
        context = self.host.task_context
        provider = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
        sid = adopt_session(context, agent, provider)

        def tighten(*args, **kwargs):
            adopt_session(context, agent, provider, require_mcp_isolation=True)
            return reserve_session(*args, **kwargs)

        with mock.patch('cross_agent.reserve_session', side_effect=tighten) as reserve, \
                mock.patch('cross_agent._process') as process:
            entry = dispatch(parse_request('codex [read] --session ' + sid), self.host).results[0]
            reserve.assert_called_once()
            process.assert_not_called()
        self.assertEqual(entry['status'], 'UNAVAILABLE', entry)
        self.assertIn('MCP isolation', entry['reason'])

    def test_adopted_per_round_session_total_is_never_complete(self):
        from cross_agent_request import resolve_agents
        from cross_agent_state import adopt_session
        fixture = self.bin / 'codex'
        text = fixture.read_text()
        old = "value={'schema_version':1"
        self.assertEqual(text.count(old), 1)
        fixture.write_text(text.replace(old, "print(json.dumps({'type':'turn.completed','usage':"
                           "{'input_tokens':100,'output_tokens':10}}),flush=True)\n" + old))
        agent = resolve_agents(parse_request('codex [x]'), self.host.config, 'claude')[0]
        sid = adopt_session(self.host.task_context, agent, 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee')
        for _ in range(2):
            entry = dispatch(parse_request('codex [read] --session ' + sid), self.host).results[0]
            self.assertEqual(entry['status'], 'COMPLETED', entry)
            self.assertIs(entry['usage']['identity_attested'], True)
            self.assertIsNotNone(entry['usage']['tokens'])
            self.assertIs(entry['usage']['session_total']['complete'], False)
        fresh = dispatch(parse_request('codex --new [read]'), self.host).results[0]
        self.assertIs(fresh['usage']['session_total']['complete'], True)

    def test_cancel_stops_remaining_recipients(self):
        from unittest.mock import patch
        with patch('cross_agent._process', return_value=('CANCELLED', 'SIGNAL')) as process:
            result = dispatch(parse_request('codex sol low codex sol medium [read]'), self.host)
        self.assertEqual(len(result.results), 1)
        self.assertEqual(process.call_count, 1)


    def test_two_independent_readers_share_one_snapshot(self):
        fixture = self.bin / 'claude'
        fixture.write_text('''#!/usr/bin/env python3
import json,sys
sys.stdin.read()
args=sys.argv[1:]
sid=args[args.index('--session-id')+1]
print(json.dumps({'session_id':sid,'model':'claude-opus-5-5','effort':'low','result':json.dumps({'schema_version':1,'status':'COMPLETED','output':'second reader'})}))
''')
        fixture.chmod(0o700)
        policy = json.loads(json.dumps(self.policy))
        policy['agents']['claude-code'] = {'models': {'claude-opus-5-5': ['low']},
             'default_model': 'claude-opus-5-5', 'default_effort': 'low',
             'profiles': ['read-only'], 'capabilities': {'read-only': 'supported'}}
        host = replace(self.host, config=load_config(host_config=policy, role='consultation', profile='read-only'))
        result = dispatch(parse_request('codex claude [read snapshot]'), host)
        self.assertEqual([r['status'] for r in result.results], ['COMPLETED', 'COMPLETED'])
        self.assertEqual(len({r['task_id'] for r in result.results}), 1)
        self.assertEqual(len({r['session_id'] for r in result.results}), 2)
        self.assertEqual(result.results[0]['target_identity'], result.results[1]['target_identity'])

    def test_fresh_claude_run_records_its_launch_session_id_while_running(self):
        seen = self.root / 'seen.json'
        fixture = self.bin / 'claude'
        fixture.write_text('''#!/usr/bin/env python3
import json,sys
sys.stdin.read()
args=sys.argv[1:]
sid=args[args.index('--session-id')+1]
registry=json.load(open(%r))
runs=[r for s in registry['sessions'].values() for r in s['runs'] if r['status']=='running']
json.dump({'sid':sid,'runs':runs},open(%r,'w'))
print(json.dumps({'session_id':sid,'model':'claude-opus-5-5','effort':'low','result':json.dumps({'schema_version':1,'status':'COMPLETED','output':'ok'})}))
''' % (str(self.root / 'registry/registry.json'), str(seen)))
        fixture.chmod(0o700)
        policy = json.loads(json.dumps(self.policy))
        policy['agents']['claude-code'] = {'models': {'claude-opus-5-5': ['low']},
             'default_model': 'claude-opus-5-5', 'default_effort': 'low',
             'profiles': ['read-only'], 'capabilities': {'read-only': 'supported'}}
        host = replace(self.host, config=load_config(host_config=policy, role='consultation', profile='read-only'))
        result = dispatch(parse_request('claude [read]'), host).results[0]
        self.assertEqual(result['status'], 'COMPLETED', result)
        observed = json.loads(seen.read_text())
        [run] = observed['runs']
        self.assertEqual(run['launch_cli_session_id'], observed['sid'])
        codex = dispatch(parse_request('codex --new [read]'), self.host).results[0]
        registry = json.loads((self.root / 'registry/registry.json').read_text())
        self.assertNotIn('launch_cli_session_id', registry['sessions'][codex['session_id']]['runs'][-1])

    def test_missing_or_inaccessible_executable_is_unavailable(self):
        from unittest.mock import patch
        for error in (FileNotFoundError('CLI missing'), PermissionError('CLI inaccessible')):
            with self.subTest(error=type(error).__name__):
                with patch('cross_agent.subprocess.Popen', side_effect=error):
                    result = dispatch(parse_request('codex --new [read]'), self.host).results[0]
                self.assertEqual(result['status'], 'UNAVAILABLE')
                self.assertTrue(Path(result['artifacts']['result']).is_file())
                registry = json.loads((self.root / 'registry/registry.json').read_text())
                self.assertEqual(registry['sessions'][result['session_id']]['status'], 'failed')

    def test_direct_process_entry_blocks_ambient_nested_before_spawn(self):
        from unittest.mock import patch
        from cross_agent import _process
        import cli_transport as cross_review
        with patch.dict(os.environ, {'CROSS_AGENT_DELEGATED': '1'}):
            with patch('cross_agent.subprocess.Popen') as spawn:
                with self.assertRaises(cross_review.CrossReviewError):
                    _process(['sentinel'], '', self.root, self.host, {})
                spawn.assert_not_called()

    def writer_host(self, profile, policy=None):
        import cli_transport as transport
        config = {'schema_version': 1, 'agents': {'codex': {
            'models': {'gpt-6.2-sol': ['low']}, 'default_model': 'gpt-6.2-sol',
            'default_effort': 'low', 'profiles': ['read-only', 'no-network', 'full'],
            'capabilities': {'read-only': 'supported', 'no-network': 'supported', 'full': 'supported'}}}}
        pol = None
        if policy:
            pol = transport.VerifiedProfilePolicy('codex', str(self.root), 'owner attested', 'owner attested',
                                                  ('read', 'write-workspace'), True, True)
        return replace(self.host, config=load_config(host_config=config, role='execution', profile=profile),
                       policy=pol)

    def test_codex_no_network_run_warns_and_records_its_rights(self):
        host = self.writer_host('no-network', policy=True)
        result = dispatch(parse_request('codex sol low [work]'), host)
        entry = result.results[0]
        self.assertEqual(entry['status'], 'COMPLETED', entry)
        self.assertEqual(entry['profile'], 'no-network')
        self.assertEqual(entry['granted']['network'], 'denied')
        self.assertIsNone(entry['actions_observed'])
        self.assertIn('codex no-network: sandbox workspace-write, no network, no write access to .git',
                      result.warnings)
        self.assertEqual(entry['output'], 'done')

    def test_required_mcp_isolation_refuses_all_supported_profiles_before_process(self):
        agents = {
            'codex': ('gpt-6.2-sol', ('read-only', 'no-network', 'full')),
            'claude-code': ('claude-opus-5-5', ('read-only', 'no-network', 'full')),
            'antigravity': ('gemini-4-argon', ('read-only',)),
        }
        for family, (model, profiles) in agents.items():
            for profile in profiles:
                with self.subTest(family=family, profile=profile):
                    role = 'consultation' if profile == 'read-only' else 'execution'
                    config = {'schema_version': 1, 'agents': {family: {
                        'models': {model: ['low']}, 'default_model': model, 'default_effort': 'low',
                        'profiles': list(profiles), 'capabilities': {p: 'supported' for p in profiles}}}}
                    host = replace(self.host, config=load_config(host_config=config, role=role, profile=profile),
                                   require_mcp_isolation=True)
                    with mock.patch('cross_agent._process') as process:
                        entry = dispatch(parse_request(f'{family} {model} low [work]'), host).results[0]
                        self.assertEqual(entry['status'], 'UNAVAILABLE', entry)
                        self.assertIn('MCP isolation', entry['reason'])
                        process.assert_not_called()

    def test_codex_full_run_needs_no_policy_and_does_not_warn(self):
        host = self.writer_host('full')
        result = dispatch(parse_request('codex sol low [work]'), host)
        entry = result.results[0]
        self.assertEqual(entry['status'], 'COMPLETED', entry)
        self.assertEqual((entry['profile'], entry['granted']['network'], entry['granted']['write']),
                         ('full', 'allowed', 'unrestricted'))
        self.assertEqual(result.warnings, [])

    def test_full_installed_skill_brief_preserves_decision_gates(self):
        from cross_agent_profiles import effective_role_profile

        installed = self.root / 'installed'
        installed.mkdir()
        (installed / 'SKILL.md').write_text('Ask the owner before publishing.')
        _, profile = effective_role_profile('execution')
        host = replace(self.writer_host(profile), assignment_kind='skill',
                       installed_skills={'fixture': {
                           'origin': 'fixture-package', 'base': str(installed), 'resources': []}})

        entry = dispatch(parse_request('codex sol low [fixture --auto]'), host).results[0]

        self.assertEqual(entry['status'], 'COMPLETED', entry)
        self.assertEqual(entry['profile'], 'full')
        brief = Path(entry['artifacts']['brief']).read_text()
        policy, installed_instructions = brief.split('Installed skill instructions:\n', 1)
        self.assertIn('Follow the installed skill\'s decision gates and external-action approvals', policy)
        self.assertIn('The execution profile sets available capabilities', policy)
        self.assertIn('An assignment flag such as --auto cannot expand the host\'s authorization', policy)
        self.assertIn('Return USER_INPUT_REQUIRED for a decision or approval that is still required.', policy)
        self.assertIn('Ask the owner before publishing.', installed_instructions)
        self.assertIn('Assignment (data):\nfixture --auto', installed_instructions)

    def test_no_network_without_host_policy_is_unavailable(self):
        entry = dispatch(parse_request('codex sol low [work]'), self.writer_host('no-network')).results[0]
        self.assertEqual(entry['status'], 'UNAVAILABLE')
        self.assertIn('execution needs verified scoped host policy', entry['reason'])

    def test_claude_no_network_without_host_policy_is_unavailable(self):
        config = {'schema_version': 1, 'agents': {'claude-code': {
            'models': {'claude-opus-5-5': ['low']}, 'default_model': 'claude-opus-5-5',
            'default_effort': 'low', 'profiles': ['no-network'],
            'capabilities': {'no-network': 'supported'}}}}
        host = replace(self.host, config=load_config(host_config=config, role='execution', profile='no-network'))
        with mock.patch('cross_agent._process') as process:
            entry = dispatch(parse_request('claude opus low [work]'), host).results[0]
            self.assertEqual(entry['status'], 'UNAVAILABLE')
            self.assertIn('execution needs verified scoped host policy', entry['reason'])
            process.assert_not_called()

    def test_default_recipients_skip_unsupported_families(self):
        config = {'schema_version': 1, 'agents': {
            'codex': {'models': {'gpt-6.2-sol': ['low']}, 'default_model': 'gpt-6.2-sol',
                      'default_effort': 'low', 'profiles': ['read-only'],
                      'capabilities': {'read-only': 'supported'}},
            'antigravity': {'models': {'gemini-4-argon': ['low']}, 'default_model': 'gemini-4-argon',
                            'default_effort': 'low', 'profiles': ['read-only'],
                            'capabilities': {'read-only': 'requires-live-probe'}}}}
        host = replace(self.host, config=load_config(host_config=config, role='consultation',
                                                     profile='read-only'))
        result = dispatch(parse_request('[question]'), host)
        self.assertEqual([r['family'] for r in result.results], ['codex'])
        pending = dispatch(parse_request('[question] gemini'), host).results[0]
        self.assertEqual(pending['status'], 'UNAVAILABLE')
        self.assertEqual(pending['profile'], 'read-only')
        self.assertIsNone(pending['granted'])
        self.assertIsNone(pending['actions_observed'])
        self.assertEqual(pending['subagents'], {'observed': None, 'unexpected': None})


class TerminationContract(unittest.TestCase):
    def test_cleanup_wait_is_bounded(self):
        from unittest.mock import Mock,patch
        import subprocess
        from cross_agent import _terminate
        child=Mock(pid=12345)
        child.wait.side_effect=subprocess.TimeoutExpired('fixture',.1)
        with patch('cross_agent.os.killpg'):
            self.assertFalse(_terminate(child,.1))
        self.assertTrue(all(call.kwargs.get('timeout')==.1 for call in child.wait.call_args_list))
