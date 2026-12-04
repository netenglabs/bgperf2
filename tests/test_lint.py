'''Static lint, run with the suite so the pre-commit gate, pre-push and the
hosted workflow all enforce it without a separate step.

The scope is ruff.toml's: pyflakes (unused or undefined names, dead
assignments), syntax errors, stale `noqa` comments, and bugbear B005, B017 and
B026. Only tracked files are linted, so an
untracked scratch script cannot block a commit it is not part of.
'''
import subprocess
import sys

import pytest

from conftest import REPO_ROOT

CONFIG = REPO_ROOT / 'ruff.toml'


def ruff(*args, cwd=REPO_ROOT):
    # --no-cache: the suite must not write a .ruff_cache into the checkout.
    return subprocess.run([sys.executable, '-m', 'ruff', 'check', '--no-cache',
                           '--output-format', 'concise', *args],
                          cwd=cwd, capture_output=True, text=True)


def tracked():
    '''Tracked .py files present in the working tree (a deletion not yet
    staged is still listed by git, but there is nothing left to lint).'''
    names = subprocess.run(['git', '-C', str(REPO_ROOT), 'ls-files', '-z', '*.py'],
                           capture_output=True, text=True, check=True).stdout.split('\0')
    return [name for name in names if name and (REPO_ROOT / name).is_file()]


def test_the_tree_is_lint_clean():
    # --force-exclude keeps ruff.toml's excludes in force for explicit paths.
    result = ruff('--force-exclude', *tracked())
    assert result.returncode == 0, (
        'ruff found problems (scope in ruff.toml). Fix them; an import that '
        'only looks unused because another module reads it through this one '
        'is written `name as name`.\n' + result.stdout + result.stderr)


def test_the_lint_scope_covers_every_tracked_python_file():
    '''A clean result over zero files would also pass the test above. The
    expected set comes from git; this fails if ruff's configuration drops any
    of it.'''
    expected = tracked()
    shown = ruff('--show-files', '--force-exclude', *expected).stdout.splitlines()
    linted = {str((REPO_ROOT / line.strip()).resolve().relative_to(REPO_ROOT.resolve()))
              for line in shown if line.strip().endswith('.py')}
    missing = sorted(set(expected) - linted)
    assert expected and not missing, missing


def test_the_configured_rules_catch_an_unused_import(tmp_path):
    planted = tmp_path / 'planted.py'
    planted.write_text('import os\n')
    caught = ruff('--config', str(CONFIG), str(planted), cwd=tmp_path)
    assert caught.returncode == 1 and 'F401' in caught.stdout, caught.stdout + caught.stderr
    planted.write_text('import os\nprint(os.sep)\n')
    clean = ruff('--config', str(CONFIG), str(planted), cwd=tmp_path)
    assert clean.returncode == 0, clean.stdout + clean.stderr


@pytest.mark.parametrize('code, source', [
    # B005 fires only when the characters repeat, as eos.py's did.
    ('B005', "version = '4.30.0F (engineering build)'\nversion.strip('(engineering build)')\n"),
    ('B017', 'import pytest\n\n\ndef test_x():\n    with pytest.raises(Exception):\n        pass\n'),
    ('B026', 'def f(*a, **k):\n    pass\n\n\nf(k=1, *(2,))\n'),
])
def test_each_adopted_bugbear_rule_catches_its_case(tmp_path, code, source):
    """Each rule adopted in static-checks S8 still fires under this config."""
    planted = tmp_path / 'test_planted.py'
    planted.write_text(source)
    caught = ruff('--config', str(CONFIG), str(planted), cwd=tmp_path)
    assert caught.returncode == 1 and code in caught.stdout, caught.stdout + caught.stderr
