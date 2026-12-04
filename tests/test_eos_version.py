'''The EOS version keeps its own characters when the build suffix is removed.

Found by ruff B005 (static-checks S8): `.strip('(engineering build)')` strips
any of those characters from both ends, so a version ending in one of them
lost it. `4.33.0F-dbg (engineering build)` read as `4.33.0F-`.
'''
import json

import pytest

import eos


class FakeDocker:
    def __init__(self, version):
        self.version = version

    def exec_create(self, **kwargs):
        return {'Id': 'x'}

    def exec_start(self, *args, **kwargs):
        return json.dumps({'version': self.version}).encode()


@pytest.mark.parametrize('reported, expected', [
    ('4.33.0F-dbg (engineering build)', '4.33.0F-dbg'),
    ('4.30.0F-33452396.4300F (engineering build)', '4.30.0F-33452396.4300F'),
    ('4.32.1F', '4.32.1F'),
    ('4.30.0F (engineering build) \n', '4.30.0F'),
    ('4.31.0-build', '4.31.0-build')])
def test_the_version_keeps_its_own_characters(monkeypatch, reported, expected):
    monkeypatch.setattr(eos, 'dckr', FakeDocker(reported))
    target = eos.EosTarget.__new__(eos.EosTarget)
    target.name = 'eos'
    assert target.exec_version_cmd() == expected
