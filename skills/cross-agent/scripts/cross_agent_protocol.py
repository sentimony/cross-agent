"""Host-owned protocol v1, installed resource scope, and explicit owner adapter I/O."""
import json
import re
from pathlib import Path
import subprocess

PROTOCOL_VERSION = 1
HOST_FIELDS = frozenset(('schema_version', 'protocol_version', 'task_id', 'session_id',
    'run_id', 'provider_id', 'owner_id', 'adapter_id', 'contract_version', 'task_kind',
    'host', 'role', 'operation', 'profile', 'model', 'effort', 'target_identity',
    'origin', 'resources', 'status', 'artifacts', 'usage', 'integration',
    'owner_context', 'task_selection'))


def _secret_name(name):
    """True for a secret-looking field or variable name; camelCase is split first (dbPass)."""
    return bool(_SECRET_PATTERN.search(re.sub(r'(?<=[a-z0-9])(?=[A-Z])', '_', str(name))))


class AdapterPayload(dict):
    """The payload of a valid adapter response, with the adapter's stderr kept beside it."""
    stderr = ''


class ProtocolError(ValueError):
    """Unavailable/incompatible trusted protocol input, before model dispatch.

    An owner adapter failure also carries stage and a bounded, redacted stderr excerpt."""
    stage = None
    owner_error = None


STDERR_LIMIT = 500
# Short names (db_pass, PWD, PIN) count only as whole words, so passed or spinner do not.
_SECRET_PATTERN = re.compile(r'TOKEN|KEY|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|BEARER'
                          r'|(?<![A-Za-z])(?:PASS|PWD|PIN)(?![A-Za-z])', re.I)


def secret_values(value, key='', secret=False):
    """String values of at least 4 characters under a secret-named field (TOKEN, KEY, SECRET,
    ...) or any of its descendants, anywhere in value."""
    secret = secret or _secret_name(key)
    if isinstance(value, dict):
        for name, item in value.items():
            yield from secret_values(item, str(name), secret)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from secret_values(item, key, secret)
    elif isinstance(value, str) and len(value) >= 4 and secret:
        yield value
    elif secret and isinstance(value, (int, float)) and not isinstance(value, bool) and len(str(value)) >= 4:
        yield str(value)


def adapter_stderr(text, secrets=()):
    """Bounded adapter stderr for messages: control characters become spaces, values of
    secret-looking environment variables and of the given secrets (the secret-named fields
    of the request the adapter received) are masked, and the text is cut to STDERR_LIMIT."""
    import os
    text = text or ''
    values = [v for n, v in os.environ.items() if len(v) >= 6 and _secret_name(n)]
    values += [s for s in secrets if len(s) >= 4]
    # The child's text mode turned CRLF and CR into LF, so a multi-line secret is also matched in
    # that form. Mask before the control characters are replaced.
    # The request reaches the adapter as JSON, so an adapter may echo the escaped, repr or
    # unicode-escaped form too.
    forms = {form for v in values for form in (v, v.replace('\r\n', '\n').replace('\r', '\n'),
                                                json.dumps(v)[1:-1], json.dumps(v, ensure_ascii=False)[1:-1],
                                                repr(v)[1:-1], ascii(v)[1:-1],
                                                v.encode('unicode_escape').decode('ascii'))}
    # One more level, for an adapter that prints repr() or JSON of the raw request text.
    # repr() of a document that holds both quote kinds escapes the apostrophe and doubles
    # the backslashes, which repr() of the bare value does not.
    def repr_in_mixed_quotes(f):
        return repr('"\'' + f)[1:-1][3:]
    forms |= {escape(f)[1:-1] if escape is not repr_in_mixed_quotes else escape(f)
              for f in list(forms) for escape in (repr, json.dumps, repr_in_mixed_quotes)}
    # Find every match in the original text and replace the merged ranges, so values that
    # contain or overlap each other all disappear.
    # A lookahead finds overlapping repeats of one value too.
    spans = sorted((m.start(), m.start() + len(form)) for form in forms
                   for m in re.finditer('(?=' + re.escape(form) + ')', text))
    merged = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in reversed(merged):
        text = text[:start] + '***' + text[end:]
    text = text.encode('utf-8', 'replace').decode('utf-8')  # a lone surrogate becomes ?
    text = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', ' ', text).strip()
    marker = '...(truncated)'
    return text if len(text) <= STDERR_LIMIT else text[:STDERR_LIMIT - len(marker)] + marker


def _adapter_error(message, stage, stderr, secrets=()):
    detail = adapter_stderr(stderr, secrets)
    error = ProtocolError(message + (': ' + detail if detail else ''))
    error.stage, error.owner_error = stage, detail or None
    return error


def validate_binding(value, required=()):
    if not isinstance(value, dict):
        raise ProtocolError('Owner adapter unavailable')
    for key in ('owner_id', 'adapter_id'):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ProtocolError('Missing adapter identity: ' + key)
    for key in ('protocol_version', 'contract_version'):
        if type(value.get(key)) is not int or value[key] != 1:
            raise ProtocolError('Incompatible adapter ' + key)
    caps = value.get('capabilities')
    if (not isinstance(caps, list) or any(not isinstance(c, str) for c in caps)
            or len(caps) != len(set(caps)) or not set(required).issubset(caps)):
        raise ProtocolError('Required adapter capability unavailable')
    return dict(value)


def envelope(host, payload):
    if not isinstance(host, dict) or not isinstance(payload, dict):
        raise ProtocolError('Protocol host/payload must be objects')
    if set(payload) & (HOST_FIELDS | set(host)):
        raise ProtocolError('Domain payload cannot overwrite host fields')
    return dict(host, payload=dict(payload))


def prepare_stop(value):
    """Validate an owner prepare outcome; return only whitelisted early-stop fields."""
    if not isinstance(value, dict):
        raise ProtocolError('Invalid owner prepare result')
    if value.get('accepted') is True:
        if (set(value) - {'accepted', 'context', 'brief_metrics'} or 'context' not in value
                or not isinstance(value['context'], str)):
            raise ProtocolError('Invalid accepted owner context')
        if 'brief_metrics' in value and not isinstance(value['brief_metrics'], dict):
            raise ProtocolError('Invalid owner prepare field: brief_metrics must be an object')
        return None
    if (value.get('accepted') is not False
            or set(value) - {'accepted', 'status', 'reason', 'handoff', 'evidence'}
            or value.get('status') not in ('USER_INPUT_REQUIRED', 'BLOCKED', 'UNAVAILABLE')
            or not isinstance(value.get('reason'), str) or not value['reason'].strip()
            or ('handoff' in value and not isinstance(value['handoff'], dict))
            or ('evidence' in value and not isinstance(value['evidence'], list))):
        raise ProtocolError('Invalid owner prepare stop')
    return {k: value[k] for k in ('status', 'reason', 'handoff', 'evidence') if k in value}


def _resource(base, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ProtocolError('Resource must be relative to the installed skill')
    path = (base / relative).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise ProtocolError('Missing or denied installed resource: ' + relative)
    try:
        if path.stat().st_size > 1024 * 1024:
            raise ProtocolError('Installed resource exceeds context budget')
        return path.read_text('utf-8')
    except (OSError, UnicodeError) as exc:
        raise ProtocolError('Installed resource unavailable: ' + relative) from exc


def load_skill_context(name, installed):
    value = installed.get(name) if isinstance(installed, dict) else None
    if not isinstance(value, dict):
        raise ProtocolError('Explicit skill unavailable in trusted installed scope: ' + name
                            + ' (the first word of the assignment is read as the name of an installed skill;'
                            + ' installed: ' + (', '.join(sorted(installed)) if isinstance(installed, dict) and installed else 'none') + ')')
    if not isinstance(value.get('base'), str) or not isinstance(value.get('origin'), str):
        raise ProtocolError('Installed skill needs origin and absolute base')
    base = Path(value['base'])
    if not base.is_absolute() or not base.is_dir():
        raise ProtocolError('Installed skill base unavailable')
    base = base.resolve()
    resources = value.get('resources', [])
    if not isinstance(resources, list) or any(not isinstance(p, str) for p in resources) or len(resources) != len(set(resources)):
        raise ProtocolError('Invalid installed resource allowlist')
    return {'origin': value['origin'], 'base': str(base),
            'instructions': _resource(base, value.get('instructions', 'SKILL.md')),
            'resources': {name: _resource(base, name) for name in resources},
            'integration_required': value.get('integration_required', False)}


def adapter_call(binding, stage, host, payload, *, timeout=30):
    """Invoke an installed, host-allowlisted entrypoint; never child-supplied code."""
    import os
    from cli_transport import ensure_not_nested
    ensure_not_nested(os.environ)
    binding = validate_binding(binding, (stage,))
    try:
        base = Path(binding['installed_root']).resolve(strict=True)
        entry = Path(binding['entrypoint']).resolve(strict=True)
        interpreter = Path(binding['interpreter']).resolve(strict=True)
    except (KeyError, OSError, TypeError) as exc:
        raise ProtocolError('Installed adapter entrypoint unavailable') from exc
    if (not base.is_dir() or not entry.is_file() or not entry.is_relative_to(base)
            or not interpreter.is_absolute() or not interpreter.is_file()):
        raise ProtocolError('Adapter entrypoint outside installed allowlist')
    request = envelope(dict(host, schema_version=1, protocol_version=1,
                            owner_id=binding['owner_id'], adapter_id=binding['adapter_id'],
                            contract_version=binding['contract_version'], stage=stage), payload)
    process = None
    try:
        process = subprocess.run([str(interpreter), str(entry), '--stage', stage],
            input=json.dumps(request), capture_output=True, text=True, timeout=timeout,
            env={'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'PYTHONDONTWRITEBYTECODE': '1',
                 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
                 'CROSS_AGENT_DELEGATED': '1', 'CROSS_REVIEW_DEPTH': '1'}, check=False)
        response = json.loads(process.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        stderr = process.stderr if process is not None else getattr(exc, 'stderr', None)
        if isinstance(stderr, bytes):
            stderr = stderr.decode('utf-8', 'replace')
        raise _adapter_error('Owner adapter failed: ' + stage, stage, stderr, tuple(secret_values(request))) from exc
    expected = {'schema_version': 1, 'protocol_version': 1,
                'owner_id': binding['owner_id'], 'adapter_id': binding['adapter_id'],
                'contract_version': binding['contract_version'], 'stage': stage}
    identity_ok = (isinstance(response, dict) and set(response) == set(expected) | {'payload'}
                   and all(type(response.get(k)) is type(v) and response[k] == v for k, v in expected.items())
                   and isinstance(response['payload'], dict))
    if process.returncode or not isinstance(response, dict):
        text = process.stderr
        if not (text or '').strip() and identity_ok:
            # No stderr: a structured reason in a verified envelope still explains the refusal.
            reason = response['payload'].get('reason')
            text = reason if isinstance(reason, str) else text
        raise _adapter_error('Owner adapter rejected: ' + stage, stage, text, tuple(secret_values(request)))
    if not identity_ok:
        raise ProtocolError('Owner adapter response identity mismatch')
    payload = AdapterPayload(response['payload'])
    payload.stderr = process.stderr if isinstance(process.stderr, str) else ''
    return payload
