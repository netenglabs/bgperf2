'''Static type check, run with the suite like the lint in test_lint.py.

basedpyright (`standard` mode, pyrightconfig.json) checks the tracked .py
files against the committed `.basedpyright/baseline.json`, which grandfathers
the diagnostics that existed when the check was introduced:

- any diagnostic not in the baseline fails;
- the baseline only shrinks: when a baselined diagnostic is fixed, its entry
  must be removed in the same change;
- the suite never writes the committed file. basedpyright silently rewrites
  whichever baseline it is given whenever an entry goes stale, so it is only
  ever given a temporary copy here.

To remove fixed entries, or to grandfather a diagnostic deliberately, rewrite
the baseline over exactly the files and interpreter this test uses, then
review its diff:
    ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py --write-baseline
The prefix announces the rewrite: this file refuses to rewrite without it,
and in Claude Code scripts/baseline_write_guard.py denies, first, any
command carrying the flag without the variable.
A bare `basedpyright --writebaseline` reads pyrightconfig.json's include list,
which also picks up untracked files, so it is not the same rewrite.
'''
import json
import os
import shutil
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

CONFIG = REPO_ROOT / 'pyrightconfig.json'
BASELINE = REPO_ROOT / '.basedpyright' / 'baseline.json'
REWRITE = 'ALLOW_BASELINE_WRITE=1 venv/bin/python tests/test_types.py --write-baseline'


def basedpyright(config, *args, cwd):
    # --pythonpath: resolve third-party imports from the interpreter running
    # the suite, not pyrightconfig.json's `venv`, which a worktree may lack.
    return subprocess.run([sys.executable, '-m', 'basedpyright', '-p', str(config),
                           '--pythonpath', sys.executable, *args],
                          cwd=cwd, capture_output=True, text=True)


def check(config, baseline, *files, cwd):
    return basedpyright(config, '--baselinefile', str(baseline), '--outputjson', *files, cwd=cwd)


def tracked():
    '''Tracked .py files present in the working tree: an untracked scratch
    file cannot fail a commit it is not part of.'''
    names = subprocess.run(['git', '-C', str(REPO_ROOT), 'ls-files', '-z', '*.py'],
                           capture_output=True, text=True, check=True).stdout.split('\0')
    return [name for name in names if name and (REPO_ROOT / name).is_file()]


def report(result):
    '''The JSON report, or a failure that says why there is none.

    When the baseline it was given shrinks, basedpyright prints an
    `updated ... went down by N` line before the report, even with
    `--outputjson`, so the report starts at the first `{`.
    '''
    try:
        return json.loads(result.stdout[result.stdout.index('{'):])
    except ValueError:
        pytest.fail('basedpyright gave no JSON report (is the venv bootstrapped '
                    'from the current lock?)\n' + result.stdout + result.stderr)


@pytest.fixture(scope='module')
def repo_run(tmp_path_factory):
    copy = tmp_path_factory.mktemp('baseline') / 'baseline.json'
    shutil.copyfile(BASELINE, copy)
    committed = BASELINE.read_bytes()
    files = tracked()
    result = check(CONFIG, copy, *files, cwd=REPO_ROOT)
    return {'result': result, 'files': files, 'copy': copy, 'committed': committed}


def test_no_type_diagnostic_outside_the_baseline(repo_run):
    result = repo_run['result']
    found = report(result)
    listed = '\n'.join(f"{d['file']}:{d['range']['start']['line'] + 1}: {d['message']} ({d.get('rule')})"
                       for d in found['generalDiagnostics'] if d['severity'] == 'error')
    assert result.returncode == 0, (
        'basedpyright found diagnostics not in .basedpyright/baseline.json. '
        'Fix them; grandfather one only deliberately, by rewriting the '
        f'baseline (`{REWRITE}`) and reviewing its diff.\n' + listed + result.stderr)


def test_the_type_check_covers_every_tracked_python_file(repo_run):
    '''A pass over zero files would also satisfy the test above. The expected
    count comes from git.'''
    analysed = report(repo_run['result'])['summary']['filesAnalyzed']
    assert repo_run['files'] and analysed == len(repo_run['files'])


def test_the_baseline_holds_no_fixed_diagnostics(repo_run):
    assert repo_run['copy'].read_bytes() == repo_run['committed'], (
        'Diagnostics recorded in .basedpyright/baseline.json no longer occur. '
        f'Remove their entries in this change: `{REWRITE}`.')


def test_the_suite_leaves_the_committed_baseline_untouched(repo_run):
    assert BASELINE.read_bytes() == repo_run['committed']


def test_the_baseline_method_catches_new_and_fixed_diagnostics(tmp_path):
    '''The repo tests above rely on two basedpyright behaviours: a diagnostic
    missing from the baseline fails the run, and a fixed one shrinks the
    baseline file it was given. Both are checked on a two-error project.'''
    config = tmp_path / 'pyrightconfig.json'
    config.write_text(json.dumps({'include': ['*.py'], 'typeCheckingMode': 'standard',
                                  'pythonVersion': '3.14'}))
    source = tmp_path / 'probe.py'
    two = ('import re\n\n\ndef a(t: str) -> str:\n    return re.match("x", t).group(0)\n'
           '\n\ndef b(t: str) -> str:\n    return re.match("y", t).group(0)\n')
    source.write_text(two)
    written = basedpyright(config, '--writebaseline', cwd=tmp_path)
    baseline = tmp_path / '.basedpyright' / 'baseline.json'
    assert baseline.is_file(), written.stdout + written.stderr
    original = baseline.read_bytes()

    copy = tmp_path / 'copy.json'
    shutil.copyfile(baseline, copy)
    assert check(config, copy, cwd=tmp_path).returncode == 0
    assert copy.read_bytes() == original

    source.write_text(two + '\n\ndef c() -> int:\n    return "text"\n')
    shutil.copyfile(baseline, copy)
    assert check(config, copy, cwd=tmp_path).returncode == 1

    source.write_text(two.replace('return re.match("y", t).group(0)',
                                  'found = re.match("y", t)\n    return found.group(0) if found else ""'))
    shutil.copyfile(baseline, copy)
    shrunk = check(config, copy, cwd=tmp_path)
    assert shrunk.returncode == 0
    assert copy.read_bytes() != original
    assert baseline.read_bytes() == original
    # The report is still readable when the run also announces the shrink.
    assert report(shrunk)['summary']['filesAnalyzed'] == 1


def write_baseline():
    '''Rewrite the committed baseline over the same files and interpreter the
    tests use. Its diff is what a reviewer reads.'''
    result = basedpyright(CONFIG, '--writebaseline', *tracked(), cwd=REPO_ROOT)
    first = result.stdout.splitlines()[0] if result.stdout else ''
    # The file always exists, so its presence proves nothing: basedpyright
    # says `updated ...baseline.json` when it wrote one.
    if first.startswith('updated ') and 'baseline.json' in first:
        print(first)
        return 0
    print('basedpyright did not rewrite the baseline:\n' + result.stdout + result.stderr,
          file=sys.stderr)
    return 1


if __name__ == '__main__':
    if sys.argv[1:] != ['--write-baseline']:
        sys.exit('This file runs under pytest. To rewrite the baseline: '
                 f'{REWRITE}')
    if os.environ.get('ALLOW_BASELINE_WRITE') != '1':
        sys.exit('Refused: rewriting the baseline can grandfather new diagnostics. '
                 f'If that is deliberate, run `{REWRITE}` and review the diff.')
    sys.exit(write_baseline())
