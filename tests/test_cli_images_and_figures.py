'''`images` lists every local tag without a traceback, and graphs close
every figure they open.'''

import matplotlib.pyplot as plt
import pytest

import bgperf2
from bio_routing import BioRouting
from holo import Holo
from maghemite import Maghemite
from rustbgpd import RustBGPD


@pytest.fixture(autouse=True)
def no_open_figures():
    plt.close('all')
    yield
    plt.close('all')


class TestTheImagesRef:
    def test_a_release_resolves_as_before(self):
        assert bgperf2.images_ref(RustBGPD, '0.81.0') == RustBGPD.RELEASE_IMAGE
        assert bgperf2.images_ref(RustBGPD, None) == RustBGPD.RELEASE_IMAGE

    @pytest.mark.parametrize('cls', [RustBGPD, Holo, BioRouting, Maghemite])
    def test_a_hand_tagged_version_is_shown_not_raised(self, cls):
        # Each of these refuses a version it cannot map to a ref, and a tag
        # made outside prepare/update can be anything.
        with pytest.raises(ValueError) as refusal:
            cls.resolve_ref('0.81.0-admission-02-original')
        shown = bgperf2.images_ref(cls, '0.81.0-admission-02-original')
        assert shown == '(no ref: {0})'.format(refusal.value)

    def test_images_lists_every_daemon_past_a_hand_tagged_one(self, monkeypatch, capsys):
        listed = {
            'rustbgpd': RustBGPD,
            'zzz': type('Later', (RustBGPD,), {'IMAGE_REPO': 'bgperf/zzz'}),
        }
        monkeypatch.setattr(bgperf2, 'BUILDABLE_IMAGES', listed)
        monkeypatch.setattr(bgperf2.dckr, 'images', lambda: [])
        monkeypatch.setattr(RustBGPD, 'built_versions',
                            classmethod(lambda cls, images: ['0.81.0-admission-02-original']))
        monkeypatch.setattr(bgperf2, 'checkable_versions', lambda cls, built: {})
        monkeypatch.setattr(bgperf2, 'TARGET_CLASSES', {
            name: type(name, (), {'IMAGE_REPO': name,
                                  'built_versions': classmethod(lambda cls, images: [])})
            for name in ('srlinux', 'junos', 'eos')})
        bgperf2.images(None)
        out = capsys.readouterr().out
        assert '0.81.0-admission-02-original' in out
        assert '(no ref: rustbgpd version must be' in out
        assert 'zzz (bgperf/zzz)' in out


class TestFiguresAreClosed:
    def row(self, name):
        header = [f.strip() for f in bgperf2.stats_header().split(',')]
        row = [0] * len(header)
        row[header.index('filters')] = ''
        for column, value in (('name', name), ('peers', '4'),
                              ('prefixes per peer', '100'), ('failed', ''),
                              ('policy rules', 0), ('policy match', ''),
                              ('policy hit', '')):
            row[header.index(column)] = value
        return row

    def test_a_batch_graph_leaves_no_figure_open(self, tmp_path):
        rows = [self.row('bird'), self.row('frr_c')]
        bgperf2.create_batch_graphs(rows, 't', results_dir=str(tmp_path))
        assert plt.get_fignums() == []
        assert (tmp_path / 'bgperf_t_elapsed.png').exists()

    def test_the_per_run_graphs_leave_no_figure_open(self, tmp_path):
        # elapsed, cpu, mem used, monitor received, neighbors, idle, free mem
        samples = [[0, 10, 2 ** 30, 0, 1, 90, 2 ** 31],
                   [1, 20, 2 ** 30, 50, 1, 80, 2 ** 31]]
        bgperf2.create_bench_graphs(samples, prefix='run', results_dir=str(tmp_path))
        assert plt.get_fignums() == []
        assert len(list(tmp_path.glob('run_*.png'))) == 6
