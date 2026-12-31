"""Host-owned private task/session selection and atomic run reservations."""
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple
import fcntl
import json
import os
import stat
import time
import unicodedata
import uuid
from contextlib import contextmanager
from urllib.parse import quote

from cross_agent_profiles import canonical_profile, profile_matches_role


@dataclass(frozen=True)
class TaskContext:
    registry_path: str
    repo: str
    conversation_id: str
    active_task_ids: Tuple[str, ...] = ()
    canonical_issue: Optional[str] = None
    preserve_review_role: bool = False


@dataclass(frozen=True)
class SessionDecision:
    status: str
    reason: str
    task_id: Optional[str] = None
    session_id: Optional[str] = None
    resume: bool = False
    cli_session_id: Optional[str] = None
    family: Optional[str] = None
    model: Optional[str] = None
    effort: Optional[str] = None
    role: Optional[str] = None
    profile: Optional[str] = None
    detail: Optional[str] = None


class StateError(ValueError):
    status = 'BLOCKED'


class IsolationRequired(StateError):
    pass


class CorruptRegistry(StateError):
    def __init__(self):
        super().__init__('CORRUPT_REGISTRY')


def _field(session, key):
    """Field of a stored session or a decision; a legacy 'execution' profile reads as 'no-network'."""
    value = session[key] if isinstance(session, dict) else getattr(session, key)
    return canonical_profile(value) if key == 'profile' else value


def _mismatch(session, key):
    """Name the fields on which a selected session differs from the request, with the stored
    and requested values, and how to align a profile or role difference."""
    parts = ['%s: session %s, request %s' % (name, _field(session, name), value)
             for name, value in key.items() if _field(session, name) != value]
    detail = '; '.join(parts)
    if any(part.startswith(('profile:', 'role:')) for part in parts):
        detail += ('; align the request with the session: --mode, or "profile" and "role" in the '
                   'host JSON (a no-network session also needs "policy")')
    return detail


def _private(st, is_dir, path, label):
    expected = stat.S_ISDIR if is_dir else stat.S_ISREG
    where = 'UNSAFE_REGISTRY_PATH: %s %s' % (label, path)
    if not expected(st.st_mode):
        raise StateError(where + ' is not a ' + ('directory' if is_dir else 'regular file'))
    if st.st_uid != os.getuid():
        raise StateError(where + ' owner uid %d, expected uid %d' % (st.st_uid, os.getuid()))
    if st.st_mode & 0o077:
        raise StateError(where + ' mode %o, expected %s' % (st.st_mode & 0o777, '700' if is_dir else '600'))
    if not is_dir and st.st_nlink != 1:
        raise StateError(where + ' has %d hard links, expected 1' % st.st_nlink)


def _open_private(directory, name, flags, base):
    try:
        fd = os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            _private(os.fstat(fd), False, base / name, 'registry file')
        except BaseException:
            os.close(fd)
            raise
        return fd
    except OSError as exc:
        raise StateError('UNSAFE_REGISTRY_PATH') from exc



def _provider_key(value):
    # UUID spelling cannot create a second owner; legacy opaque IDs stay exact.
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return value


def _provider_binding(session):
    # Older schema-1 records have only the verified/resumable field.
    ids = [session.get(key) for key in ('cli_session_id', 'observed_cli_session_id')
           if session.get(key) is not None]
    if any(not isinstance(value, str) or not value.strip() or value == 'unknown' for value in ids):
        raise ValueError('invalid provider binding')
    if len({_provider_key(value) for value in ids}) > 1:
        raise ValueError('inconsistent provider binding')
    return ids[0] if ids else None


def _provider_bindings(session):
    """All IDs ever observed by this owner, including failed/unexpected runs."""
    primary = _provider_binding(session)
    ids = {_provider_key(primary)} if primary is not None else set()
    for run in session['runs']:
        if not isinstance(run, dict):
            raise ValueError('invalid provider observation run')
        observed = run.get('observed_cli_session_ids', [])
        if (not isinstance(observed, list)
                or any(not isinstance(value, str) or not value.strip() or value == 'unknown'
                       for value in observed) or len(set(observed)) != len(observed)):
            raise ValueError('invalid provider observation ledger')
        ids.update(_provider_key(value) for value in observed)
    return ids



def _quarantine_collisions(data, session, run, provider_ids):
    """Persist contamination on both contexts while retaining a single ID owner."""
    keys = {_provider_key(value) for value in provider_ids}
    collision = False
    for other in data['sessions'].values():
        if other['session_id'] == session['session_id'] or other['family'] != session['family']:
            continue
        for provider_id in keys.intersection(_provider_bindings(other)):
            collision = True
            for affected, peer in ((session, other), (other, session)):
                evidence = dict(provider_id=provider_id, other_session_id=peer['session_id'],
                                source_session_id=session['session_id'], source_run_id=run['run_id'])
                conflicts = affected.setdefault('provider_conflicts', [])
                if evidence not in conflicts:
                    conflicts.append(evidence)
    return collision


def observe_provider_sessions(context, session_id, run_id, provider_ids):
    """Atomically retain provider provenance, independently of resume attestation."""
    if (not isinstance(provider_ids, (tuple, list))
            or any(not isinstance(value, str) or not value.strip() or value == 'unknown'
                   for value in provider_ids)):
        raise StateError('INVALID_UPDATE')
    with _registry(context) as data:
        session = _session(data, context, session_id)
        run = _owned_run(session, run_id)
        claimed = set()
        for other in data['sessions'].values():
            if other['session_id'] != session_id and other['family'] == session['family']:
                claimed.update(_provider_bindings(other))
        collision = _quarantine_collisions(data, session, run, provider_ids)
        observations = run.setdefault('observed_cli_session_ids', [])
        available = [provider_id for provider_id in provider_ids if _provider_key(provider_id) not in claimed]
        for provider_id in available:
            if provider_id not in observations:
                observations.append(provider_id)
        # Keep the old single binding readable; unexpected IDs live only in the
        # run ledger and can never replace the verified resumable identity.
        if available and _provider_binding(session) is None:
            session['observed_cli_session_id'] = available[0]
    # Commit newly seen IDs even when another observed ID already has an owner.
    if collision:
        raise StateError('PROVIDER_SESSION_COLLISION')
    if session.get('provider_conflicts'):
        raise StateError('PROVIDER_SESSION_QUARANTINED')


def _validate(data):
    if (not isinstance(data, dict) or set(data) != {'schema_version', 'tasks', 'sessions', 'conversations'}
            or type(data['schema_version']) is not int or data['schema_version'] != 1
            or any(not isinstance(data[key], dict) for key in ('tasks', 'sessions', 'conversations'))):
        raise CorruptRegistry()
    try:
        for task_id, task in data['tasks'].items():
            if (task['task_id'] != task_id or not isinstance(task['repo'], str)
                    or (task['canonical_issue'] is not None and not isinstance(task['canonical_issue'], str))):
                raise ValueError()
        provider_bindings = set()
        for sid, session in data['sessions'].items():
            if session['session_id'] != sid or session['task_id'] not in data['tasks']:
                raise ValueError()
            for key in ('repo', 'family', 'model', 'effort', 'role', 'profile', 'status'):
                if not isinstance(session[key], str):
                    raise ValueError()
            if session['cli_session_id'] is not None and not isinstance(session['cli_session_id'], str):
                raise ValueError()
            if not isinstance(session['runs'], list):
                raise ValueError()
            if (session['repo'] != data['tasks'][session['task_id']]['repo']
                    or session['role'] not in ('review', 'consultation', 'execution')
                    or not profile_matches_role(session['role'], session['profile'])
                    or session['status'] not in ('idle', 'running', 'completed', 'failed', 'blocked')
                    or session['cli_session_id'] == ''
                    or type(session.get('explicit_consultation', False)) is not bool
                    or type(session.get('require_mcp_isolation', False)) is not bool
                    or (session.get('explicit_consultation') and session['profile'] != 'read-only')
                    or type(session.get('adopted', False)) is not bool):
                raise ValueError()
            conflicts = session.get('provider_conflicts', [])
            if not isinstance(conflicts, list):
                raise ValueError()
            for conflict in conflicts:
                if (not isinstance(conflict, dict) or set(conflict) != {
                        'provider_id', 'other_session_id', 'source_session_id', 'source_run_id'}
                        or any(not isinstance(value, str) or not value.strip() for value in conflict.values())
                        or conflict['provider_id'] == 'unknown'
                        or conflict['other_session_id'] == sid
                        or conflict['other_session_id'] not in data['sessions']
                        or conflict['source_session_id'] not in data['sessions']):
                    raise ValueError()
                source = data['sessions'][conflict['source_session_id']]
                if (source['family'] != session['family']
                        or data['sessions'][conflict['other_session_id']]['family'] != session['family']
                        or not any(run['run_id'] == conflict['source_run_id'] for run in source['runs'])):
                    raise ValueError()
            for provider_id in _provider_bindings(session):
                binding = (session['family'], provider_id)
                if binding in provider_bindings:
                    raise ValueError()
                provider_bindings.add(binding)
            run_ids = set()
            running = 0
            for run in session['runs']:
                if (not isinstance(run['run_id'], str) or not run['run_id']
                        or run['run_id'] in run_ids or type(run['pid']) is not int
                        or run['pid'] <= 0 or not isinstance(run['artifact_path'], str)
                        or not Path(run['artifact_path']).is_absolute()
                        or type(run['started_at']) not in (int, float)
                        or run['status'] not in ('running', 'completed', 'failed', 'blocked')):
                    raise ValueError()
                run_ids.add(run['run_id'])
                running += run['status'] == 'running'
                for name in ('cli_session_id', 'observed_cli_session_id', 'launch_cli_session_id',
                             'actual_model', 'actual_effort', 'reason', 'result_path', 'label'):
                    if name in run and (not isinstance(run[name], str) or not run[name]):
                        raise ValueError()
                if 'label' in run and not _label_ok(run['label']):
                    raise ValueError()
                if 'brief_metrics' in run and not isinstance(run['brief_metrics'], dict):
                    raise ValueError()
                if run['status'] != 'running' and type(run['finished_at']) not in (int, float):
                    raise ValueError()
            if running > 1 or (running == 1) != (session['status'] == 'running'):
                raise ValueError()
        for tasks in data['conversations'].values():
            if not isinstance(tasks, list) or any(t not in data['tasks'] for t in tasks):
                raise ValueError()
    except (KeyError, TypeError, ValueError) as exc:
        raise CorruptRegistry() from exc


def _empty():
    return {'schema_version': 1, 'tasks': {}, 'sessions': {}, 'conversations': {}}


def _registry_dir(context):
    path = Path(context.registry_path)
    if not path.is_absolute() or '..' in path.parts:
        raise StateError('UNSAFE_REGISTRY_PATH')
    # Do not resolve a symlink and accidentally trust its destination.
    for parent in reversed((path,) + tuple(path.parents)):
        if parent.is_symlink():
            raise StateError('UNSAFE_REGISTRY_PATH')
    return path


def _open_snapshot(directory, base, attempts=3):
    """Open registry.json for the lock-free read. A writer's os.replace between open
    and fstat leaves the opened old inode with no links: reopen the current name.
    Several links and every other unsafe case are still refused."""
    for _ in range(attempts):
        try:
            fd = os.open('registry.json', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        except OSError as exc:
            raise StateError('UNSAFE_REGISTRY_PATH') from exc
        try:
            st = os.fstat(fd)
            if not (stat.S_ISREG(st.st_mode) and st.st_nlink == 0):
                _private(st, False, base / 'registry.json', 'registry file')
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise StateError('UNSAFE_REGISTRY_PATH')


def _load(directory, base, snapshot=False):
    try:
        os.stat('registry.json', dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return _empty()
    fd = (_open_snapshot(directory, base) if snapshot
          else _open_private(directory, 'registry.json', os.O_RDONLY, base))
    try:
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            raw = stream.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise StateError('REGISTRY_TOO_LARGE')
            data = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise CorruptRegistry() from exc
    _validate(data)
    return data


def read_registry(context):
    """Validated snapshot without the lock or a rewrite; writers replace atomically.
    A missing registry reads as empty and nothing is created."""
    path = _registry_dir(context)
    # Lock-free read assumes every writer goes through _registry, which publishes a
    # complete fsynced temporary file with os.replace; a reader never sees a partial file.
    try:
        directory = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return _empty()
    except OSError as exc:
        raise StateError('UNSAFE_REGISTRY_PATH') from exc
    try:
        _private(os.fstat(directory), True, path, 'registry_path')
        return _load(directory, path, snapshot=True)
    finally:
        os.close(directory)


@contextmanager
def _registry(context):
    path = _registry_dir(context)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    directory = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    lock = None
    try:
        _private(os.fstat(directory), True, path, 'registry_path')
        lock = _open_private(directory, 'registry.lock', os.O_RDWR | os.O_CREAT, path)
        deadline = time.monotonic() + 2
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise StateError('REGISTRY_BUSY')
                time.sleep(0.01)
        data = _load(directory, path)
        yield data
        _validate(data)
        name = '.registry-' + str(uuid.uuid4())
        fd = _open_private(directory, name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, path)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(data, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, 'registry.json', src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
    finally:
        if lock is not None:
            os.close(lock)
        os.close(directory)


def _decide(data, request, ctx, agent, role, profile):
    """Decide on a registry document in memory; the caller owns persistence."""
    profile = canonical_profile(profile)
    if role == 'consultation' and ctx.preserve_review_role:
        role = 'review'

    def blocked(reason, task=None, detail=None):
        return SessionDecision('BLOCKED', reason, task, detail=detail)
    if request.explicit_consultation and profile != 'read-only':
        return blocked('INCOMPATIBLE_SESSION')
    tasks = data['tasks']
    selector = request.task_selector
    if selector and selector != 'new':
        if selector not in tasks:
            return blocked('UNKNOWN_TASK')
        candidates = [selector]
    elif selector == 'new':
        candidates = []
    elif request.session_selector:
        selected = data['sessions'].get(request.session_selector)
        if selected is None:
            return blocked('UNKNOWN_SESSION')
        candidates = [selected['task_id']]
    elif ctx.canonical_issue:
        candidates = [key for key, value in tasks.items()
                      if value['repo'] == ctx.repo and value['canonical_issue'] == ctx.canonical_issue]
    else:
        candidates = list(ctx.active_task_ids or data['conversations'].get(ctx.conversation_id, []))
    if any(task not in tasks for task in candidates):
        return blocked('UNKNOWN_TASK')
    if len(candidates) > 1:
        return blocked('AMBIGUOUS_TASK')
    if candidates:
        task_id = candidates[0]
        task = tasks[task_id]
        if task['repo'] != ctx.repo:
            return blocked('REPO_MISMATCH', task_id)
        if ctx.canonical_issue and task['canonical_issue'] != ctx.canonical_issue:
            return blocked('ISSUE_MISMATCH', task_id)
    else:
        issue = None if selector == 'new' else ctx.canonical_issue
        task_id = ('issue:' + quote(json.dumps([ctx.repo, issue], separators=(',', ':')), safe='')
                   if issue else str(uuid.uuid4()))
        tasks[task_id] = {'task_id': task_id, 'repo': ctx.repo, 'canonical_issue': issue}
    key = dict(task_id=task_id, repo=ctx.repo, family=agent.family, model=agent.model,
               effort=agent.effort, role=role, profile=profile)
    sessions = data['sessions']
    compatible = [s for s in sessions.values() if all(_field(s, k) == v for k, v in key.items())]
    if request.session_selector:
        selected = sessions.get(request.session_selector)
        if selected is None:
            return blocked('UNKNOWN_SESSION', task_id)
        if selected not in compatible:
            return blocked('INCOMPATIBLE_SESSION', task_id, _mismatch(selected, key))
        compatible = [selected]
    if not request.new_session and len(compatible) > 1:
        return blocked('AMBIGUOUS_SESSION', task_id)
    data['conversations'][ctx.conversation_id] = [task_id]
    if compatible and not request.new_session:
        session = compatible[0]
        if session.get('provider_conflicts'):
            return blocked('PROVIDER_SESSION_QUARANTINED', task_id)
        if request.explicit_consultation:
            session['explicit_consultation'] = True
        return SessionDecision('READY', 'RESUME', task_id, session['session_id'], True,
                               session.get('cli_session_id'), agent.family, agent.model,
                               agent.effort, role, profile)
    reason = 'EXPLICIT_NEW' if request.new_session else 'NEW_SESSION'
    siblings = [s for s in sessions.values() if s['task_id'] == task_id and s['family'] == agent.family]
    if siblings and not request.new_session:
        changed = [k.upper() for k in ('model', 'effort', 'role', 'profile')
                   if all(_field(s, k) != key[k] for s in siblings)]
        reason = 'CHANGED_' + '_'.join(changed) if changed else 'NEW_SESSION'
    sid = str(uuid.uuid4())
    sessions[sid] = dict(key, session_id=sid, cli_session_id=None, status='idle', runs=[],
                         require_mcp_isolation=False, explicit_consultation=request.explicit_consultation)
    return SessionDecision('READY', reason, task_id, sid, False, None,
                           agent.family, agent.model, agent.effort, role, profile)


def _validated(role, profile):
    if role not in ('review', 'consultation', 'execution') or not profile_matches_role(role, profile):
        raise StateError('INVALID_ROLE_PROFILE')


def select_session(request, task_context, agent, role, profile):
    """Select metadata only; reserve_session must win before starting a process."""
    _validated(role, profile)
    with _registry(task_context) as data:
        return _decide(data, request, task_context, agent, role, profile)


def preview_registry(task_context):
    """A copy of a lock-free registry snapshot for preview_session, with the task ids the
    registry holds now. Several recipients share one copy, so each decision sees the earlier
    ones, as in a real run."""
    snapshot = read_registry(task_context)
    return json.loads(json.dumps(snapshot)), frozenset(snapshot['tasks'])


def preview_session(request, task_context, agent, role, profile, preview=None):
    """The decision select_session would take now, computed on a copy of a lock-free
    snapshot: nothing is created or written. Returns (decision, runs, new_task): runs is the
    number of earlier runs of the session that would be resumed (0 for a new one) and
    new_task tells that the task is not in the registry yet. Pass one preview_registry
    result for all recipients of a request."""
    _validated(role, profile)
    data, known_tasks = preview or preview_registry(task_context)
    decision = _decide(data, request, task_context, agent, role, profile)
    runs = len(data['sessions'][decision.session_id]['runs']) if decision.resume else 0
    return decision, runs, decision.task_id is not None and decision.task_id not in known_tasks


OWNER_REFUSED = 'OWNER_REFUSED'


def _turn_ended(run):
    """True for a completed run, and for a failed or blocked one whose reviewer turn ended: the
    run recorded the provider session it reached (a BLOCKED answer, an owner refusal), or was
    released with reason OWNER_REFUSED. The provider session saw that run's target either way."""
    if run.get('status') == 'completed':
        return True
    if run.get('status') not in ('failed', 'blocked'):
        return False
    return (run.get('reason') == OWNER_REFUSED or bool(run.get('observed_cli_session_id'))
            or bool(run.get('observed_cli_session_ids')) or bool(run.get('cli_session_id')))


def last_target_run(runs):
    """The newest run whose reviewer turn ended, so shaped the provider session; a failed,
    blocked or still running attempt did not, and its recorded target must not stand for the
    session."""
    for run in reversed(runs):
        if _turn_ended(run):
            return run
    return None


def implicit_review_continuation(request, task_context, agent):
    """True for a review (role review or profile read-only) that names no continuation: no
    --session, --task or --new, and no canonical_issue (the host chose the task)."""
    return not (request.session_selector or request.task_selector or request.new_session
                or task_context.canonical_issue
                or (agent.role != 'review' and canonical_profile(agent.profile) != 'read-only'))


def changed_review_target(request, task_context, agent, target_identity, preview=None):
    """For a review (role review or profile read-only) that would resume a session without an
    explicit --session, --task or --new (a host that names a canonical_issue has chosen the task, so the
    rule leaves it alone): the earlier run's target identity when it differs from
    target_identity, so the caller starts a new task instead. Returns None when the request
    names its continuation, would not resume, or the target is unchanged or not recorded;
    else a dict with task_id, session_id, earlier_runs and previous_target_identity. Reads a
    lock-free snapshot and writes nothing."""
    if not implicit_review_continuation(request, task_context, agent):
        return None
    try:
        decision, runs, _ = preview_session(request, task_context, agent, agent.role,
                                            agent.profile, preview)
        if decision.status != 'READY' or not decision.resume or not runs:
            return None
        data, _known = preview or preview_registry(task_context)
        last = last_target_run(data['sessions'][decision.session_id]['runs'])
        if last is None:
            return None
        previous = json.loads((Path(last['artifact_path']) / 'identity.json').read_text('utf-8'))
    except (StateError, OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(previous, dict) or previous == target_identity:
        return None
    return {'task_id': decision.task_id, 'session_id': decision.session_id, 'earlier_runs': runs,
            'previous_target_identity': previous}


def adopt_session(context, agent, cli_session_id, *, require_mcp_isolation=False):
    """Bind an existing provider session, started outside the launcher, to a new registry
    session so later runs resume it. The trusted host supplies the ID; repeating the
    call with the same agent and task returns the same session, any other owner,
    including the same agent under another canonical issue, is refused."""
    if type(require_mcp_isolation) is not bool:
        raise StateError('INVALID_MCP_REQUIREMENT')
    try:
        provider = str(uuid.UUID(cli_session_id))
    except (TypeError, ValueError, AttributeError):
        raise StateError('INVALID_PROVIDER_SESSION')
    if provider != cli_session_id.lower():
        raise StateError('INVALID_PROVIDER_SESSION')
    ctx = context
    key = dict(repo=ctx.repo, family=agent.family, model=agent.model, effort=agent.effort,
               role=agent.role, profile=canonical_profile(agent.profile))
    with _registry(ctx) as data:
        for session in data['sessions'].values():
            if session['family'] == agent.family and provider in _provider_bindings(session):
                issue = data['tasks'][session['task_id']]['canonical_issue']
                if all(_field(session, k) == v for k, v in key.items()) and issue == ctx.canonical_issue:
                    if require_mcp_isolation:
                        session['require_mcp_isolation'] = True
                    return session['session_id']
                raise StateError('PROVIDER_SESSION_OWNED: registry session_id %s owns this provider '
                                 'session; continue it with run --session %s using the agent, model, effort, '
                                 'role, profile and issue of that session' % (session['session_id'], session['session_id']))
        issue = ctx.canonical_issue
        task_id = ('issue:' + quote(json.dumps([ctx.repo, issue], separators=(',', ':')), safe='')
                   if issue else str(uuid.uuid4()))
        data['tasks'].setdefault(task_id, {'task_id': task_id, 'repo': ctx.repo,
                                           'canonical_issue': issue})
        sid = str(uuid.uuid4())
        data['sessions'][sid] = dict(key, task_id=task_id, session_id=sid,
                                     cli_session_id=provider, observed_cli_session_id=provider,
                                     adopted=True, require_mcp_isolation=require_mcp_isolation,
                                     explicit_consultation=False, status='idle', runs=[])
        return sid


def _session(data, context, session_id):
    session = data['sessions'].get(session_id)
    if not session or session['repo'] != context.repo:
        raise StateError('UNKNOWN_SESSION')
    return session


def _recover(session):
    for run in session['runs']:
        if run['status'] != 'running':
            continue
        try:
            os.kill(run['pid'], 0)
        except ProcessLookupError:
            run.update(status='failed', reason='PROCESS_EXITED', finished_at=time.time())
            session['status'] = 'failed'
        except PermissionError:
            raise StateError('SESSION_BUSY')
        else:
            raise StateError('SESSION_BUSY')


def _label_ok(label):
    return (isinstance(label, str) and 0 < len(label) <= 40
            and not any(unicodedata.category(char) == 'Cc' for char in label))


def check_label(label):
    """A run label is short text without control characters (any Unicode Cc)."""
    if not _label_ok(label):
        raise StateError('INVALID_LABEL: --label must be 1-40 characters without control characters')
    return label


def reserve_session(context, decision, artifact_path, launch_cli_session_id=None, label=None,
                    brief_metrics=None, target_identity=None):
    """Return host run UUID; atomically reject another live owner.

    launch_cli_session_id is the provider session ID the launcher assigns to a fresh
    run (Claude Code --session-id). It only locates the run's transcript while it is
    running; it is not a verified or resumable binding and owns nothing.

    target_identity is given for a review that continues a session on its own: when another
    run of that session finished with a different target after the selection, the
    reservation is refused (TARGET_CHANGED) so the review does not inherit that context.
    """
    if decision.status != 'READY':
        raise StateError(decision.reason)
    if not isinstance(artifact_path, str) or not Path(artifact_path).is_absolute():
        raise StateError('INVALID_ARTIFACT_PATH')
    if label is not None:
        check_label(label)
    if brief_metrics is not None and not isinstance(brief_metrics, dict):
        raise StateError('INVALID_UPDATE')
    if launch_cli_session_id is not None:
        if decision.cli_session_id is not None:
            raise StateError('INVALID_UPDATE')
        try:
            if str(uuid.UUID(launch_cli_session_id)) != launch_cli_session_id:
                raise ValueError()
        except (TypeError, ValueError, AttributeError) as exc:
            raise StateError('INVALID_UPDATE') from exc
    with _registry(context) as data:
        session = _session(data, context, decision.session_id)
        if session.get('provider_conflicts'):
            raise StateError('PROVIDER_SESSION_QUARANTINED')
        if session.get('require_mcp_isolation'):
            raise IsolationRequired('required MCP isolation cannot be verified')
        if (session['task_id'] != decision.task_id
                or any(_field(decision, key) != _field(session, key)
                       for key in ('family', 'model', 'effort', 'role', 'profile'))
                or decision.cli_session_id != session['cli_session_id']):
            raise StateError('INCOMPATIBLE_SESSION')
        _recover(session)
        last = last_target_run(session['runs'])
        if target_identity is not None and decision.resume and last is not None:
            try:
                previous = json.loads((Path(last['artifact_path']) / 'identity.json').read_text('utf-8'))
            except (OSError, ValueError, KeyError, TypeError):
                previous = None
            if isinstance(previous, dict) and previous != target_identity:
                raise StateError('TARGET_CHANGED: another run of session %s finished with a different target '
                                 'after the selection; run again, or pass --session %s to continue it'
                                 % (decision.session_id, decision.session_id))
        run_id = str(uuid.uuid4())
        run = dict(run_id=run_id, pid=os.getpid(), status='running',
                   artifact_path=artifact_path, started_at=time.time())
        if launch_cli_session_id is not None:
            run['launch_cli_session_id'] = launch_cli_session_id
        if label is not None:
            run['label'] = label
        if brief_metrics is not None:
            run['brief_metrics'] = brief_metrics
        session['runs'].append(run)
        session['status'] = 'running'
        return run_id


def _owned_run(session, run_id):
    matches = [r for r in session['runs'] if r['run_id'] == run_id]
    if not matches or matches[0]['status'] != 'running' or matches[0]['pid'] != os.getpid():
        raise StateError('RUN_NOT_OWNED')
    return matches[0]


def _update(data, session, run, fields, allow_quarantined=False):
    if set(fields) - {'cli_session_id', 'observed_cli_session_id', 'actual_model', 'actual_effort', 'reason', 'result_path'}:
        raise StateError('INVALID_UPDATE')
    if any(not isinstance(v, str) or not v for v in fields.values()):
        raise StateError('INVALID_UPDATE')
    provider_fields = {key: fields[key] for key in ('cli_session_id', 'observed_cli_session_id')
                       if key in fields}
    if provider_fields:
        try:
            provider_id = _provider_binding(provider_fields)
        except ValueError as exc:
            raise StateError('IDENTITY_MISMATCH') from exc
        # Collision evidence survives other failed attestation, including a
        # resumed run returning another owner's provider identity.
        if _quarantine_collisions(data, session, run, [provider_id]):
            raise StateError('PROVIDER_SESSION_COLLISION')
    if session.get('provider_conflicts') and not allow_quarantined:
        raise StateError('PROVIDER_SESSION_QUARANTINED')
    for field, key in (('actual_model', 'model'), ('actual_effort', 'effort')):
        if field in fields and fields[field] != session[key]:
            raise StateError('IDENTITY_MISMATCH')
    if provider_fields:
        previous_id = _provider_binding(session)
        if previous_id is not None and _provider_key(previous_id) != _provider_key(provider_id):
            raise StateError('IDENTITY_MISMATCH')
        session.update(provider_fields)
    run.update(fields)


def update_session(context, session_id, run_id, **fields):
    conflict = None
    with _registry(context) as data:
        session = _session(data, context, session_id)
        try:
            _update(data, session, _owned_run(session, run_id), fields)
        except StateError as exc:
            if str(exc) != 'PROVIDER_SESSION_COLLISION':
                raise
            conflict = exc
    if conflict is not None:
        raise conflict


def finish_session(context, session_id, run_id, status='completed', **fields):
    if status not in ('completed', 'failed', 'blocked'):
        raise StateError('INVALID_RUN_STATUS')
    conflict = None
    with _registry(context) as data:
        session = _session(data, context, session_id)
        run = _owned_run(session, run_id)
        try:
            _update(data, session, run, fields, allow_quarantined=status in ('failed', 'blocked'))
        except StateError as exc:
            if str(exc) != 'PROVIDER_SESSION_COLLISION':
                raise
            conflict = exc
        else:
            run.update(status=status, finished_at=time.time())
            session['status'] = status
    if conflict is not None:
        raise conflict
