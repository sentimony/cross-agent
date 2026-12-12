import unittest
from cross_agent_protocol import validate_binding, envelope, ProtocolError

class ProtocolTests(unittest.TestCase):
    def binding(self):
        return {'owner_id':'sentimony.agentic-workflow', 'adapter_id':'review',
                'contract_version':1, 'protocol_version':1,
                'capabilities':['prepare','validate','intake']}
    def test_version_pair_rejects_before_dispatch(self):
        for key in ('protocol_version','contract_version'):
            value=self.binding();value[key]=2
            with self.assertRaises(ProtocolError):validate_binding(value)
    def test_missing_adapter_and_capability(self):
        for value in (None, {}, dict(self.binding(), capabilities=['prepare'])):
            with self.assertRaises(ProtocolError):validate_binding(value, ('prepare','validate'))
    def test_payload_cannot_forge_host_fields(self):
        with self.assertRaises(ProtocolError):envelope({'task_id':'trusted','task_kind':'skill'}, {'task_id':'forged'})
    def test_valid_pair(self):
        self.assertEqual(validate_binding(self.binding(), ('prepare',))['owner_id'],'sentimony.agentic-workflow')
        self.assertEqual(envelope({'task_id':'trusted'}, {'question':'text'})['payload'], {'question':'text'})

if __name__=='__main__':unittest.main()

class AdapterIOTests(unittest.TestCase):
    def test_forged_owner_response_rejected(self):
        import json,sys,tempfile
        from pathlib import Path
        from unittest.mock import patch,Mock
        from cross_agent_protocol import adapter_call
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);entry=root/'adapter.py';entry.write_text('fixture')
            binding={'owner_id':'fixture.owner','adapter_id':'fixture','contract_version':1,
                     'protocol_version':1,'capabilities':['prepare','validate','intake'],
                     'installed_root':str(root),'entrypoint':str(entry),'interpreter':sys.executable}
            response={k:binding[k] for k in ('owner_id','adapter_id','contract_version','protocol_version')}
            response.update(schema_version=1,stage='prepare',payload={'accepted':True,'context':'fixture'})
            with patch('cross_agent_protocol.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(response))):
                self.assertTrue(adapter_call(binding,'prepare',{'task_kind':'skill'},{'assignment':'fixture'})['accepted'])
            response['owner_id']='forged'
            with patch('cross_agent_protocol.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(response))):
                with self.assertRaises(ProtocolError):adapter_call(binding,'prepare',{}, {})
    def _adapter(self, root, body):
        import sys
        entry = root / 'adapter.py'
        entry.write_text(body)
        return {'owner_id': 'fixture.owner', 'adapter_id': 'fixture', 'contract_version': 1,
                'protocol_version': 1, 'capabilities': ['prepare', 'validate', 'intake'],
                'installed_root': str(root), 'entrypoint': str(entry), 'interpreter': sys.executable}

    def test_adapter_stderr_reaches_the_error_bounded_and_without_secrets(self):
        import tempfile
        from unittest.mock import patch
        from pathlib import Path
        from cross_agent_protocol import adapter_call, STDERR_LIMIT
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binding = self._adapter(root, 'import sys\nsys.stderr.write("review summary and findings disagree")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {}, {})
            self.assertIn('Owner adapter failed: validate: review summary and findings disagree', str(caught.exception))
            self.assertEqual(caught.exception.stage, 'validate')
            self.assertEqual(caught.exception.owner_error, 'review summary and findings disagree')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("token hunter2-secret-value " + "x" * 5000)\nsys.exit(1)\n')
            with patch.dict('os.environ', {'FIXTURE_API_TOKEN': 'hunter2-secret-value'}):
                with self.assertRaises(ProtocolError) as caught:
                    adapter_call(binding, 'validate', {}, {})
            self.assertNotIn('hunter2-secret-value', str(caught.exception))
            self.assertIn('***', caught.exception.owner_error)
            self.assertLessEqual(len(caught.exception.owner_error), STDERR_LIMIT)
            self.assertTrue(caught.exception.owner_error.endswith('(truncated)'))
            binding = self._adapter(root, 'import sys\nsys.stderr.write("context carried ctx-hunter3-value")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'service_token': 'ctx-hunter3-value'}}, {})
            self.assertNotIn('ctx-hunter3-value', str(caught.exception))
            self.assertEqual(caught.exception.owner_error, 'context carried ***')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("nested ctx-private-value here")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'value': 'ctx-private-value'}}}, {})
            self.assertEqual(caught.exception.owner_error, 'nested *** here')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("pin 4821 given")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'pin': '4821'}}}, {})
            self.assertEqual(caught.exception.owner_error, 'pin *** given')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'pin': 4821}}}, {})
            self.assertEqual(caught.exception.owner_error, 'pin *** given')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("db pass hunter22 end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'db_pass': 'hunter22', 'status': 'passed'}}, {})
            self.assertEqual(caught.exception.owner_error, 'db pass *** end')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("camel hunter33 end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'dbPass': 'hunter33'}}, {})
            self.assertEqual(caught.exception.owner_error, 'camel *** end')
            from cross_agent_protocol import adapter_stderr
            self.assertEqual(adapter_stderr('lone \ud800 end'), 'lone ? end')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("lines alpha\\nbravo end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'token': 'alpha\nbravo'}}}, {})
            self.assertEqual(caught.exception.owner_error, 'lines *** end')
            binding = self._adapter(root, 'import sys\nsys.stderr.buffer.write(b"crlf alpha\\r\\nbravo and abcd-private end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {
                    'token': 'alpha\r\nbravo', 'key': 'abcd', 'secret': 'abcd-private'}}}, {})
            self.assertEqual(caught.exception.owner_error, 'crlf *** and *** end')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("long-private-prefix-other-private-value done")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {
                    'token': 'long-private-prefix', 'key': 'prefix-other-private-value'}}}, {})
            self.assertEqual(caught.exception.owner_error, '*** done')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("ab-secret-ab-secret-a end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'token': 'ab-secret-a'}}}, {})
            self.assertEqual(caught.exception.owner_error, '*** end')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("json echo alpha\\\\nbravo end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'token': 'alpha\nbravo'}}}, {})
            self.assertEqual(caught.exception.owner_error, 'json echo *** end')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("utf8 echo ключ\\\\nсекрет end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'credentials': {'token': 'ключ\nсекрет'}}}, {})
            self.assertEqual(caught.exception.owner_error, 'utf8 echo *** end')
            binding = self._adapter(root, 'import sys\nsys.stderr.write("repr " + repr({"password": "ab\\"cd\\nsecond"}) + " end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'password': 'ab"cd\nsecond'}}, {})
            self.assertEqual(caught.exception.owner_error, "repr {'password': '***'} end")
            binding = self._adapter(root, 'import sys\nsys.stderr.write("ascii " + ascii("\\u00e9\'\\"value") + " end")\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'password': 'é\'"value'}}, {})
            self.assertEqual(caught.exception.owner_error, 'ascii \'***\' end')
            body = ('import json, sys\n'
                    'request = json.load(sys.stdin)\n'
                    'keys = ("schema_version", "protocol_version", "owner_id", "adapter_id", "contract_version", "stage")\n'
                    'print(json.dumps(dict({k: request[k] for k in keys}, payload={"accepted": False, "reason": "structured cause"})))\n'
                    'sys.exit(1)\n')
            binding = self._adapter(root, body)
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {}, {})
            self.assertEqual(caught.exception.owner_error, 'structured cause')
            forged = body.replace('"stage")', '"stage")').replace('request[k] for k in keys', 'request[k] if k != "owner_id" else "other" for k in keys')
            binding = self._adapter(root, forged)
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {}, {})
            self.assertIsNone(caught.exception.owner_error)
            binding = self._adapter(root, 'import sys\nprint(repr(sys.stdin.read()), file=sys.stderr)\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'api_token': 'alpha\nbravo'}}, {})
            self.assertNotIn('alpha', caught.exception.owner_error)
            self.assertNotIn('bravo', caught.exception.owner_error)
            binding = self._adapter(root, 'import sys\nprint(repr(sys.stdin.read()), file=sys.stderr)\nsys.exit(1)\n')
            with self.assertRaises(ProtocolError) as caught:
                adapter_call(binding, 'validate', {'owner_context': {'api_token': "alpha'bravo\nsecond"}}, {})
            for part in ('alpha', 'bravo', 'second'):
                self.assertNotIn(part, caught.exception.owner_error)

    def test_valid_refusal_keeps_the_adapter_stderr_beside_the_payload(self):
        import tempfile
        from pathlib import Path
        from cross_agent_protocol import adapter_call
        body = ('import json, sys\n'
                'request = json.load(sys.stdin)\n'
                'sys.stderr.write("cause on stderr")\n'
                'keys = ("schema_version", "protocol_version", "owner_id", "adapter_id", "contract_version", "stage")\n'
                'print(json.dumps(dict({k: request[k] for k in keys}, payload={"accepted": False})))\n')
        with tempfile.TemporaryDirectory() as temporary:
            binding = self._adapter(Path(temporary), body)
            payload = adapter_call(binding, 'validate', {}, {})
        self.assertEqual(dict(payload), {'accepted': False})
        self.assertEqual(payload.stderr, 'cause on stderr')

    def test_nested_direct_adapter_call_cannot_spawn(self):
        from unittest.mock import patch
        from cross_agent_protocol import adapter_call
        from cli_transport import CrossReviewError
        with patch.dict('os.environ',{'CROSS_AGENT_DELEGATED':'1'}), patch('cross_agent_protocol.subprocess.run') as child:
            with self.assertRaises(CrossReviewError):adapter_call({},'prepare',{}, {})
            child.assert_not_called()

class OwnerContextEnvelopeTests(unittest.TestCase):
    def test_payload_cannot_replace_owner_context_or_task_selection(self):
        for field in ('owner_context','task_selection'):
            with self.subTest(field=field),self.assertRaises(ProtocolError):
                envelope({}, {field:{'review_records':['forged']}})

class PrepareOutcomeTests(unittest.TestCase):
    def test_stop_cannot_overwrite_host_fields(self):
        from cross_agent_protocol import prepare_stop
        good={'accepted':False,'status':'USER_INPUT_REQUIRED','reason':'Choose current review'}
        self.assertEqual(prepare_stop(good)['status'],'USER_INPUT_REQUIRED')
        for change in ({'task_id':'forged'},{'owner_context':{}},{'status':'COMPLETED'},
                       {'reason':''},{'handoff':[]},{'accepted':True}):
            with self.subTest(change=change),self.assertRaises(ProtocolError):
                prepare_stop(dict(good,**change))
