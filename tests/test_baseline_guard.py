'''The PreToolUse hook that makes a type-baseline rewrite an announced act.

`scripts/baseline_write_guard.py` denies a Bash command that carries
`--writebaseline` or `--write-baseline` unless the command also carries
`ALLOW_BASELINE_WRITE=1`. Run as Claude Code runs it: JSON on stdin, a deny
decision on stdout, exit 0 either way.
'''
import json
import os
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

HOOK = REPO_ROOT / 'scripts' / 'baseline_write_guard.py'


def run_hook(stdin):
    return subprocess.run([sys.executable, '-I', str(HOOK)], input=stdin,
                          capture_output=True, text=True, timeout=30)


def decision(command):
    result = run_hook(json.dumps({'tool_name': 'Bash',
                                  'tool_input': {'command': command}}))
    assert result.returncode == 0, result.stderr
    if not result.stdout.strip():
        return 'allow'
    return json.loads(result.stdout)['hookSpecificOutput']['permissionDecision']


@pytest.mark.parametrize('command', [
    'venv/bin/basedpyright --writebaseline',
    "venv/bin/basedpyright --writebaseline $(git ls-files '*.py')",
    'venv/bin/python -m basedpyright -p pyrightconfig.json --writebaseline',
    'venv/bin/python tests/test_types.py --write-baseline',
    'python3 /abs/path/tests/test_types.py --write-baseline',
    'git status && venv/bin/basedpyright --writebaseline',
    'ALLOW_BASELINE_WRITE=0 venv/bin/basedpyright --writebaseline',
    'ALLOW_BASELINE_WRITE=10 venv/bin/basedpyright --writebaseline',
    'NOT_ALLOW_BASELINE_WRITE=1 venv/bin/basedpyright --writebaseline',
    'venv/bin/python tests/test_types.py \\\n  --write-baseline',
    'cd tests; ../venv/bin/python -m test_types --write-baseline',
    'venv/bin/python -m tests.test_types --write-baseline',
    # Wrappers that hid the program from a parsing guard (S4 review).
    'env -u FOO venv/bin/basedpyright --writebaseline',
    'out=$(venv/bin/basedpyright --writebaseline)',
    "bash -c 'venv/bin/basedpyright --writebaseline'",
    'timeout 600 venv/bin/basedpyright --writebaseline',
    # A mention without the variable is denied too; the reason says how to
    # proceed (the documented cost of a textual rule).
    'git commit -m "ran venv/bin/basedpyright --writebaseline"',
])
def test_an_unannounced_rewrite_is_denied(command):
    assert decision(command) == 'deny'


@pytest.mark.parametrize('command', [
    'ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py --write-baseline',
    'ALLOW_BASELINE_WRITE=1 venv/bin/basedpyright --writebaseline',
    'env ALLOW_BASELINE_WRITE=1 venv/bin/basedpyright --writebaseline',
    'export ALLOW_BASELINE_WRITE=1; venv/bin/basedpyright --writebaseline',
    "ALLOW_BASELINE_WRITE='1' venv/bin/python tests/test_types.py --write-baseline",
    'ALLOW_BASELINE_WRITE="1" venv/bin/python tests/test_types.py --write-baseline',
    "env 'ALLOW_BASELINE_WRITE=1' venv/bin/basedpyright --writebaseline",
    'bash -c "ALLOW_BASELINE_WRITE=1 venv/bin/basedpyright --writebaseline"',
    'ALLOW_BASELINE_WRITE=1 venv/bin/basedpyright \\\n  --writebaseline',
    # A commit that says why, as CLAUDE.md asks, cites the announced command.
    'git commit -m "types: grandfather X; ran ALLOW_BASELINE_WRITE=1 '
    'venv/bin/python tests/test_types.py --write-baseline; see the diff"',
])
def test_an_announced_rewrite_is_allowed(command):
    assert decision(command) == 'allow'


@pytest.mark.parametrize('command', [
    'venv/bin/basedpyright',
    'venv/bin/python -m basedpyright --baselinefile /tmp/copy.json --outputjson',
    'venv/bin/python -m pytest tests/test_types.py -q',
    'git diff -- .basedpyright/baseline.json',
    './bgperf2.py bench -t bird -n 1 -p 1',
    "echo 'unbalanced",
])
def test_other_commands_are_untouched(command):
    assert decision(command) == 'allow'


@pytest.mark.parametrize('stdin', ['', 'not json', '[]', '{"tool_input": null}',
                                   '{"tool_input": {"command": 7}}',
                                   '{"tool_input": "ls"}', '{"tool_input": ["x"]}'])
def test_unreadable_input_fails_open(stdin):
    result = run_hook(stdin)
    assert result.returncode == 0
    assert result.stdout == ''


def test_the_denial_says_how_to_announce_it():
    result = run_hook(json.dumps({'tool_input': {
        'command': 'venv/bin/basedpyright --writebaseline'}}))
    reason = json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason']
    assert 'ALLOW_BASELINE_WRITE=1' in reason
    assert 'review the baseline diff' in reason


def test_the_hook_is_registered_for_bash():
    settings = json.loads((REPO_ROOT / '.claude' / 'settings.json').read_text())
    commands = [hook['command']
                for entry in settings['hooks']['PreToolUse']
                if entry['matcher'] == 'Bash'
                for hook in entry['hooks']]
    assert any('scripts/baseline_write_guard.py' in c for c in commands)


def test_the_test_file_refuses_an_unannounced_rewrite_itself():
    """The hook is Claude Code only; the script refuses on its own too, before
    it runs basedpyright, so the committed baseline is untouched."""
    env = {k: v for k, v in os.environ.items() if k != 'ALLOW_BASELINE_WRITE'}
    before = (REPO_ROOT / '.basedpyright' / 'baseline.json').read_bytes()
    result = subprocess.run([sys.executable, str(REPO_ROOT / 'tests' / 'test_types.py'),
                             '--write-baseline'], cwd=REPO_ROOT, env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    assert 'ALLOW_BASELINE_WRITE=1' in result.stderr
    assert (REPO_ROOT / '.basedpyright' / 'baseline.json').read_bytes() == before


def test_a_failed_rewrite_is_reported_as_one(monkeypatch):
    """The committed file always exists, so its presence proved nothing."""
    import test_types
    monkeypatch.setattr(test_types, 'basedpyright', lambda *a, **k: subprocess.CompletedProcess(
        a, 1, stdout='', stderr='No module named basedpyright'))
    assert test_types.write_baseline() == 1


def test_a_rewrite_after_a_notice_is_reported_as_done(monkeypatch):
    """basedpyright may print a notice before its `updated` line."""
    import test_types
    monkeypatch.setattr(test_types, 'basedpyright', lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout='a newer version is available\nupdated ./.basedpyright/baseline.json with 1 errors\n',
        stderr=''))
    assert test_types.write_baseline() == 0
