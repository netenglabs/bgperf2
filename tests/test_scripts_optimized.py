'''Scripts that build their help from the module docstring start under -OO.

Found by the basedpyright triage (static-checks S3b): `-OO` (or
`PYTHONOPTIMIZE=2`) strips docstrings, so `__doc__.split(...)` raised
AttributeError before the script did anything. `--help` exits in argparse,
before any git or Docker call.
'''
import os
import subprocess
import sys

import pytest

from conftest import REPO_ROOT


@pytest.mark.parametrize('script', ['scripts/push.py', 'scripts/sink_parity_check.py'])
def test_help_works_with_docstrings_stripped(script):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-OO', str(REPO_ROOT / script), '--help'],
                            cwd=REPO_ROOT, env=env, capture_output=True, text=True,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    assert 'usage:' in result.stdout
