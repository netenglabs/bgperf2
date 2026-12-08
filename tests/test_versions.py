'''Version selection: user-facing version -> git ref -> image tag.

The whole point of the mechanism is that `--version 10.1` reaches the right
FRR branch and the right image, so each hop is pinned here. None of it needs
Docker -- the mapping is pure.
'''
import pytest

from argparse import Namespace

from conftest import REPO_ROOT

import bgperf2

import base
from bird import BIRD
from flock import Flock
from frr_compiled import FRRoutingCompiled
from gobgp import GoBGP
from junos import Junos
from openbgp import OpenBGP
from rustybgp import RustyBGP


class TestResolveRef:
    @pytest.mark.parametrize('version,ref', [
        ('8', 'stable/8.0'),        # bare major means its first release
        ('9', 'stable/9.0'),
        ('10', 'stable/10.0'),
        ('8.0', 'stable/8.0'),
        ('10.1', 'stable/10.1'),
        ('10.10', 'stable/10.10'),  # not 10.1 -- see test_batch_yaml_keeps_versions_as_strings
        ('10.1.1', 'frr-10.1.1'),   # point releases are tags, not branches
        ('master', 'master'),       # raw refs pass through
        ('stable/10.4', 'stable/10.4'),
        ('deadbeef', 'deadbeef'),
    ])
    def test_frr(self, version, ref):
        assert FRRoutingCompiled.resolve_ref(version) == ref

    def test_frr_default(self):
        assert FRRoutingCompiled.resolve_ref(None) == 'master'

    @pytest.mark.parametrize('version,ref', [
        ('2.19.2', 'v2.19.2'),
        ('3.3.2', 'v3.3.2'),
        ('2.18', 'v2.18'),
        ('master', 'master'),
    ])
    def test_bird(self, version, ref):
        assert BIRD.resolve_ref(version) == ref

    def test_gobgp(self):
        assert GoBGP.resolve_ref('3.37.0') == 'v3.37.0'

    @pytest.mark.parametrize('version,ref', [
        ('2026-02', '0cc685c'),   # date labels map onto the commit they name
        ('2026-08', '9eeeebbd50'),
        ('2026-09', '783d6dfd00'),
        ('master', 'master'),     # raw refs still pass through
        ('16cc827', '16cc827'),
    ])
    def test_rustybgp(self, version, ref):
        '''RustyBGP has never cut a release, so versions are date labels.'''
        assert RustyBGP.resolve_ref(version) == ref

    def test_rustybgp_default(self):
        assert RustyBGP.resolve_ref(None) == 'master'

    @pytest.mark.parametrize('spelling', [
        '0cc685c',      # the abbreviation written in VERSION_BUILD_VARS
        '0cc685c882',   # what `rustybgpd --version` actually prints
        '0cc685',       # a shorter abbreviation than the one written here
    ])
    def test_rustybgp_sha_gets_the_same_recipe_as_its_label(self, spelling):
        '''A version is matched as typed, not as resolved, so naming a commit by
        sha has to reach its own build overrides. The abbreviation a user has in
        hand is the one the daemon printed (v0.2.0-0cc685c882), so matching the
        exact 7 characters written here would miss it and silently bundle a v4.7
        gobgp CLI with a daemon serving the v4.0 API.
        '''
        assert (RustyBGP.build_vars(spelling)['gobgp_version']
                == RustyBGP.build_vars('2026-02')['gobgp_version'])

    @pytest.mark.parametrize('spelling', ['2026-08', '9eeeebbd50',
                                          '2026-09', '783d6dfd00'])
    def test_rustybgp_2026_08_keeps_the_default_recipe(self, spelling):
        '''9eeeebbd50 was built by the default recipe (master on 2026-08-21),
        which serves the v4.7 API the default CLI speaks. 783d6dfd00 changes
        nothing under api/ since, so it keeps that recipe too.
        '''
        assert (RustyBGP.build_vars(spelling)['gobgp_version']
                == RustyBGP.BUILD_VARS['gobgp_version'])

    @pytest.mark.parametrize('spelling', ['master', '0', '16cc827', ''])
    def test_rustybgp_other_refs_keep_the_default_recipe(self, spelling):
        '''A too-short or unrelated ref must not claim the pinned commit.'''
        assert (RustyBGP.build_vars(spelling)['gobgp_version']
                == RustyBGP.BUILD_VARS['gobgp_version'])

    def test_rustybgp_builder_and_runtime_glibc_match(self):
        '''A trixie builder with a bookworm runtime builds fine and then dies at
        startup with "GLIBC_2.xx not found" -- a bench that will not come up
        rather than a build error.
        '''
        for v in (None, '2026-02', '2026-08', '2026-09'):
            build = RustyBGP.build_vars(v)
            assert build['base_image'].endswith('-bookworm')
            assert build['runtime_image'] == 'debian:bookworm'


class TestOpenBGP:
    '''OpenBGPD is repackaged, not compiled, so a version is an upstream Docker
    tag and the inherited passthrough resolve_ref() is already right.
    '''
    @pytest.mark.parametrize('version,ref', [
        ('9.2', '9.2'),
        ('8.8', '8.8'),
        ('7.3', '7.3'),   # any upstream tag works, not only the prebuilt ones
    ])
    def test_versions_are_upstream_docker_tags(self, version, ref):
        assert OpenBGP.resolve_ref(version) == ref

    def test_default_is_latest(self):
        assert OpenBGP.resolve_ref(None) == 'latest'

    def test_the_moving_tag_is_re_pulled(self):
        '''The FROM image IS the daemon under test here, so a cached copy makes
        the unversioned tag stop tracking upstream silently. A local
        openbgpd/openbgpd:latest pulled in 2025-02 kept bgperf/openbgp:latest
        at 8.8 for months after 9.2 shipped, and nothing looked wrong -- the
        run just recorded a version nobody asked for.
        '''
        assert OpenBGP.pulls_base(OpenBGP.image_tag()) is True

    @pytest.mark.parametrize('version', ['8.8', '9.2', '9.3'])
    def test_pinned_versions_are_not_re_pulled(self, version):
        '''`FROM openbgpd/openbgpd:9.2` is immutable, so a pull cannot find
        anything new -- and it is fatal when the registry is unreachable even
        though the image is already local, which would break an offline
        `prepare -t openbgp` that used to work straight from cache.
        '''
        assert OpenBGP.pulls_base(OpenBGP.image_tag(version)) is False

    def test_a_bare_repo_name_still_counts_as_the_moving_tag(self):
        '''Every daemon's __init__ defaults to the bare repo name, so it is the
        easy thing to pass -- and comparing it un-normalized against
        'bgperf/openbgp:latest' would skip the re-pull silently.
        '''
        assert OpenBGP.pulls_base('bgperf/openbgp') is True

    def test_pulling_is_off_by_default(self):
        '''Compiled daemons only use their base image as a toolchain, so
        re-pulling it every build costs time and buys nothing.
        '''
        assert base.Container.PULL_BASE is False
        assert BIRD.pulls_base(BIRD.image_tag()) is False

    def test_the_upstream_entrypoint_is_neutralized(self):
        '''openbgpd/openbgpd runs `multirun bgpd ...` as its entrypoint, so
        bgpd came up on the image's own config before bgperf could act and
        start.sh then died with "cannot bind to 0.0.0.0:179: Address in use".
        The target never peered and the run hung waiting for the monitor.
        '''
        recipe = OpenBGP.render_dockerfile(version='9.2')
        assert 'ENTRYPOINT []' in recipe


class TestImageTag:
    def test_no_version_is_latest(self):
        assert FRRoutingCompiled.image_tag() == 'bgperf/frr_c:latest'

    def test_version_becomes_the_tag(self):
        assert FRRoutingCompiled.image_tag('10.1') == 'bgperf/frr_c:10.1'
        assert BIRD.image_tag('2.19.2') == 'bgperf/bird:2.19.2'

    def test_slashes_are_flattened(self):
        '''Docker tags cannot contain '/', but a raw ref can.'''
        assert FRRoutingCompiled.image_tag('stable/10.4') == 'bgperf/frr_c:stable_10.4'

    def test_nos_images_are_versioned_too(self):
        '''cRPD is downloaded, but tagging it by version still works.'''
        assert Junos.image_tag('24.2') == 'crpd:24.2'
        assert Junos.image_tag() == 'crpd:latest'

    def test_fixed_release_daemon_rejects_versions(self):
        with pytest.raises(base.VersionNotSupported):
            Flock.image_tag('21.1.0')
        assert Flock.image_tag() == 'bgperf/flock:latest'


class TestNormalizeImageName:
    @pytest.mark.parametrize('name,expected', [
        ('bgperf/bird', 'bgperf/bird:latest'),
        ('bgperf/bird:2.19.2', 'bgperf/bird:2.19.2'),
        ('crpd', 'crpd:latest'),
        # a registry port is not a tag
        ('localhost:5000/bgperf/bird', 'localhost:5000/bgperf/bird:latest'),
        ('localhost:5000/bgperf/bird:10.1', 'localhost:5000/bgperf/bird:10.1'),
    ])
    def test_adds_the_implicit_latest_tag(self, name, expected):
        assert base.normalize_image_name(name) == expected


class TestImgExists:
    '''img_exists compared only the repository half of RepoTags[0], so every
    version tag of a daemon looked present as soon as any one of them was.
    '''
    def _fake_images(self, monkeypatch, repo_tags):
        monkeypatch.setattr(base.dckr, 'images',
                            lambda: [{'RepoTags': t} for t in repo_tags])

    def test_distinguishes_tags(self, monkeypatch):
        self._fake_images(monkeypatch, [['bgperf/frr_c:latest'], ['bgperf/frr_c:10.1']])
        assert base.img_exists('bgperf/frr_c:10.1')
        assert base.img_exists('bgperf/frr_c')          # implicit :latest
        assert not base.img_exists('bgperf/frr_c:9.0')

    def test_reads_every_tag_not_just_the_first(self, monkeypatch):
        self._fake_images(monkeypatch, [['bgperf/frr_c:latest', 'bgperf/frr_c:10.3']])
        assert base.img_exists('bgperf/frr_c:10.3')

    def test_untagged_images_do_not_crash(self, monkeypatch):
        self._fake_images(monkeypatch, [None, [], ['bgperf/bird:latest']])
        assert base.img_exists('bgperf/bird')


class TestRequireImage:
    def test_message_carries_the_build_command(self, monkeypatch):
        monkeypatch.setattr(base, 'img_exists', lambda name: False)
        with pytest.raises(base.ImageNotBuilt) as e:
            FRRoutingCompiled.require_image('10.1')
        assert './bgperf2.py update frr_c --version 10.1' in str(e.value)

    def test_downloaded_images_say_to_tag_instead(self, monkeypatch):
        monkeypatch.setattr(base, 'img_exists', lambda name: False)
        with pytest.raises(base.ImageNotBuilt) as e:
            Junos.require_image('24.2')
        assert 'docker tag' in str(e.value)
        assert 'update' not in str(e.value)

    def test_returns_the_tag_when_present(self, monkeypatch):
        monkeypatch.setattr(base, 'img_exists', lambda name: True)
        assert FRRoutingCompiled.require_image('10.1') == 'bgperf/frr_c:10.1'


class TestBuildVars:
    '''Different versions need different build instructions, not just a
    different checkout.
    '''
    def test_defaults_when_nothing_matches(self):
        assert FRRoutingCompiled.build_vars('10.2')['ubuntu_version'] == '22.04'

    def test_series_override_applies(self):
        class Pinned(FRRoutingCompiled):
            VERSION_BUILD_VARS = (('8.', {'ubuntu_version': '20.04'}),)

        assert Pinned.build_vars('8.5')['ubuntu_version'] == '20.04'
        assert Pinned.build_vars('10.2')['ubuntu_version'] == '22.04'

    def test_first_match_wins(self):
        class Pinned(FRRoutingCompiled):
            VERSION_BUILD_VARS = (
                ('10.1', {'configure_extra': '--specific'}),
                ('10', {'configure_extra': '--broad'}),
            )

        assert Pinned.build_vars('10.1')['configure_extra'] == '--specific'
        assert Pinned.build_vars('10.2')['configure_extra'] == '--broad'

    def test_callable_matcher(self):
        class Pinned(FRRoutingCompiled):
            VERSION_BUILD_VARS = ((lambda v: v.startswith('9'), {'ubuntu_version': '18.04'}),)

        assert Pinned.build_vars('9.1')['ubuntu_version'] == '18.04'


class TestRenderDockerfile:
    '''Rendering must not touch Docker -- that is what makes it useful for
    checking a recipe before spending a build on it.
    '''
    def test_ref_reaches_the_checkout(self):
        assert 'git checkout stable/10.2' in FRRoutingCompiled.render_dockerfile('10.2')
        assert 'git checkout v2.19.2' in BIRD.render_dockerfile('2.19.2')

    def test_gobgp_actually_checks_out_the_ref(self):
        '''Its Dockerfile interpolated the ref into a string with no
        placeholder, so every "version" silently built master.
        '''
        assert 'git checkout v3.37.0' in GoBGP.render_dockerfile('3.37.0')

    def test_gobgp_4_builds_on_go_1_25(self):
        '''4.12.0's go.mod needs go >= 1.25; 3.x keeps golang:latest.'''
        assert GoBGP.render_dockerfile('4.12.0').lstrip().startswith('FROM golang:1.25')
        assert GoBGP.render_dockerfile('v4.12.0').lstrip().startswith('FROM golang:1.25')
        assert GoBGP.render_dockerfile('3.37.0').lstrip().startswith('FROM golang:latest')

    def test_build_vars_reach_the_recipe(self):
        class Pinned(FRRoutingCompiled):
            VERSION_BUILD_VARS = (('8.', {'ubuntu_version': '20.04'}),)

        assert 'ARG UBUNTU_VERSION=20.04' in Pinned.render_dockerfile('8.0')
        assert 'ARG UBUNTU_VERSION=22.04' in Pinned.render_dockerfile('10.0')

    def test_override_file_wins(self, tmp_path, monkeypatch):
        d = tmp_path / 'dockerfiles' / 'frr_c'
        d.mkdir(parents=True)
        (d / '8.dockerfile').write_text('FROM scratch\n# hand written\n')
        monkeypatch.setattr(base, 'REPO_ROOT', tmp_path)

        # the whole 8.x series resolves to the one file
        assert '# hand written' in FRRoutingCompiled.render_dockerfile('8.0')
        assert '# hand written' in FRRoutingCompiled.render_dockerfile('8.5.1')
        assert '# hand written' not in FRRoutingCompiled.render_dockerfile('10.0')

    def test_more_specific_override_wins(self, tmp_path, monkeypatch):
        d = tmp_path / 'dockerfiles' / 'frr_c'
        d.mkdir(parents=True)
        (d / '10.dockerfile').write_text('FROM scratch\n# series\n')
        (d / '10.1.dockerfile').write_text('FROM scratch\n# exact\n')
        monkeypatch.setattr(base, 'REPO_ROOT', tmp_path)

        assert '# exact' in FRRoutingCompiled.render_dockerfile('10.1')
        assert '# series' in FRRoutingCompiled.render_dockerfile('10.2')

    def test_unversioned_build_ignores_overrides(self, tmp_path, monkeypatch):
        d = tmp_path / 'dockerfiles' / 'frr_c'
        d.mkdir(parents=True)
        (d / '10.dockerfile').write_text('FROM scratch\n# series\n')
        monkeypatch.setattr(base, 'REPO_ROOT', tmp_path)

        assert '# series' not in FRRoutingCompiled.render_dockerfile()


def test_shipped_dockerfile_overrides_are_usable():
    '''Anything under dockerfiles/ has to at least be a Dockerfile.'''
    for path in sorted((REPO_ROOT / 'dockerfiles').rglob('*.dockerfile')):
        text = path.read_text()
        assert 'FROM' in text, f'{path.name}: no FROM statement'
        assert path.parent.name in {'frr_c', 'bird', 'gobgp', 'rustybgp', 'openbgp',
                                    'exabgp', 'exabgp_mrtparse', 'bgpdump2', 'flock'}, \
            f'{path}: parent directory is not an image name'


class TestArgumentGuards:
    '''Combinations that used to build a mislabeled image or die partway.'''

    def _update_args(self, **kw):
        base_args = {'image': 'frr_c', 'version': None, 'versions': None,
                     'checkout': None, 'no_cache': False}
        base_args.update(kw)
        return Namespace(**base_args)

    def test_update_rejects_version_with_all(self):
        '''`update all --version 10.7` tried v10.7 on bird and gobgp and aborted
        on flock, after wasting real builds.
        '''
        with pytest.raises(SystemExit) as e:
            bgperf2.update(self._update_args(image='all', version='10.7'))
        assert 'single image' in str(e.value)

    def test_update_rejects_checkout_with_version(self):
        '''--checkout was silently dropped, shipping an image tagged 10.7 that
        was built from stable/10.7 rather than the requested sha.
        '''
        with pytest.raises(SystemExit) as e:
            bgperf2.update(self._update_args(version='10.7', checkout='1a2b3c4'))
        assert 'mutually exclusive' in str(e.value)

    def test_update_rejects_version_with_versions(self):
        '''--versions silently shadowed --version, so `--version 10.7
        --versions 8.5,9.1` built 8.5 and 9.1 and never mentioned 10.7.
        '''
        with pytest.raises(SystemExit) as e:
            bgperf2.update(self._update_args(version='10.7', versions='8.5,9.1'))
        assert 'redundant' in str(e.value)

    def test_prepare_rejects_versions_across_targets(self):
        '''`-t bird -t frr_c --versions 10.4` would build bgperf/bird:10.4 from
        the nonexistent ref v10.4.
        '''
        with pytest.raises(SystemExit) as e:
            bgperf2.prepare(Namespace(target=['bird', 'frr_c'], versions='10.4',
                                      force=False, no_cache=False))
        assert 'exactly one' in str(e.value)


class TestPrepareSurfacesStaleRecipes:
    '''`prepare` is the command an operator actually runs day to day --
    `doctor`/`images` are a separate, easy-to-forget step -- so a tag it
    skips because it already exists must still say when its own recipe has
    moved on since it was built. `v` here is always a trustworthy string
    (None, or a member of cls.VERSIONS/an explicit --versions entry), never
    a sanitized built tag, so none of checkable_versions()'s guesswork is
    needed on this path.
    '''

    def test_a_skipped_stale_tag_is_named_and_left_unbuilt(self, monkeypatch, capsys):
        stale_tag = BIRD.image_tag('2.19.2')
        monkeypatch.setattr(base.dckr, 'images', lambda: [
            {'RepoTags': [stale_tag],
             'Labels': {base.RECIPE_LABEL_KEY: 'not-the-current-hash'}}])
        built = []
        monkeypatch.setattr(
            BIRD, 'build_version',
            classmethod(lambda cls, v=None, force=False, nocache=False: built.append(v)))

        bgperf2.prepare(Namespace(target=['bird'], versions='2.19.2',
                                  force=False, no_cache=False))

        out = capsys.readouterr().out
        assert 'recipe changed since built, not rebuilt' in out
        assert stale_tag in out
        assert '2.19.2' not in built

    def test_a_skipped_tag_with_a_matching_label_says_nothing(self, monkeypatch, capsys):
        current = BIRD.current_recipe_hash('2.19.2')
        monkeypatch.setattr(base.dckr, 'images', lambda: [
            {'RepoTags': [BIRD.image_tag('2.19.2')],
             'Labels': {base.RECIPE_LABEL_KEY: current}}])
        monkeypatch.setattr(BIRD, 'build_version', classmethod(lambda cls, v=None, **k: None))

        bgperf2.prepare(Namespace(target=['bird'], versions='2.19.2',
                                  force=False, no_cache=False))

        assert 'recipe changed since built' not in capsys.readouterr().out

    def test_a_check_that_raises_is_surfaced_not_swallowed(self, monkeypatch, capsys):
        '''doctor()/images() print 'recipe check failed' for an identical
        failure; prepare -- the command that actually runs unattended --
        must not silently proceed as though nothing were wrong.
        '''
        skipped_tag = BIRD.image_tag('2.19.2')
        monkeypatch.setattr(base.dckr, 'images', lambda: [
            {'RepoTags': [skipped_tag], 'Labels': {}}])

        def boom(cls, version=None):
            raise ValueError('broken template')
        monkeypatch.setattr(BIRD, 'current_recipe_hash', classmethod(boom))
        monkeypatch.setattr(BIRD, 'build_version',
                            classmethod(lambda cls, v=None, **k: None))

        bgperf2.prepare(Namespace(target=['bird'], versions='2.19.2',
                                  force=False, no_cache=False))

        out = capsys.readouterr().out
        assert 'recipe check failed' in out
        assert skipped_tag in out
        assert 'broken template' in out


def test_remove_target_containers_covers_every_target():
    '''Derived from TARGET_CLASSES: a target registered there but missing from
    the removal list leaves its container behind, and the next bench fails on
    the duplicate name.
    '''
    import inspect
    source = inspect.getsource(bgperf2.remove_target_containers)
    assert 'TARGET_CLASSES' in source, 'removal list must derive from TARGET_CLASSES'
    names = {c.CONTAINER_NAME for c in bgperf2.TARGET_CLASSES.values()}
    assert None not in names


class TestRenderDockerfileIsQuiet:
    '''`bgperf2.py dockerfile ... > frr.dockerfile` is the obvious use, so
    nothing may print into the rendered recipe.
    '''

    def test_no_log_line_in_rendered_output(self, capsys):
        text = FRRoutingCompiled.render_dockerfile('8.5')
        captured = capsys.readouterr()
        assert captured.out == '', 'render printed to stdout: {0!r}'.format(captured.out)
        assert 'FRRoutingCompiled:' not in text
        assert text.lstrip().startswith('ARG UBUNTU_VERSION')

    def test_build_version_still_announces(self, capsys, monkeypatch):
        '''Moving the print must not lose it -- builds take 20 minutes and
        need to say what they are doing.
        '''
        monkeypatch.setattr(FRRoutingCompiled, 'build_dockerfile',
                            classmethod(lambda cls, *a, **k: None))
        monkeypatch.setattr(base, 'img_exists', lambda name: True)
        FRRoutingCompiled.build_version('8.5')
        out = capsys.readouterr().out
        assert 'bgperf/frr_c:8.5' in out and 'stable/8.5' in out


class TestRecipeDrift:
    '''`prepare`/`build_dockerfile()` skip a tag that already exists, so a
    recipe changed after that point is invisible until someone remembers to
    force a rebuild -- the trap CLAUDE.md records three times over (FRR's
    --enable-gcov, exabgp/bgpdump2's base image and autoreconf).
    RECIPE_LABEL_KEY closes it: every build carries a hash of its own
    rendered Dockerfile as an image label, read back by recipe_status() and
    surfaced by `doctor`/`images`.

    Verified separately against a real build (bgperf/openbgp:9.2, forced):
    the label round-trips through docker build's labels= argument and
    dckr.images()'s own Labels field with no extra inspect call, and editing
    the recipe without rebuilding flips recipe_status() from 'ok' to 'stale'
    while an untouched sibling tag stays 'unknown'.
    '''

    def test_hash_is_stable_and_sensitive_to_content(self):
        a = base.recipe_hash('FROM x\nRUN y\n')
        assert a == base.recipe_hash('FROM x\nRUN y\n')
        assert a != base.recipe_hash('FROM x\nRUN z\n')

    def test_label_is_none_for_a_tag_with_no_label(self, monkeypatch):
        monkeypatch.setattr(base.dckr, 'images', lambda: [
            {'RepoTags': ['bgperf/bird:latest'], 'Labels': {}}])
        assert base.img_recipe_label('bgperf/bird:latest') is None

    def test_label_is_none_for_a_tag_with_no_labels_key_at_all(self, monkeypatch):
        '''Older docker-py/API responses may omit Labels rather than send {}.'''
        monkeypatch.setattr(base.dckr, 'images', lambda: [
            {'RepoTags': ['bgperf/bird:latest']}])
        assert base.img_recipe_label('bgperf/bird:latest') is None

    def test_label_is_none_for_a_tag_that_does_not_exist(self, monkeypatch):
        monkeypatch.setattr(base.dckr, 'images', lambda: [])
        assert base.img_recipe_label('bgperf/bird:latest') is None

    def test_untagged_images_do_not_crash_the_lookup(self, monkeypatch):
        monkeypatch.setattr(base.dckr, 'images', lambda: [{'RepoTags': None}])
        assert base.img_recipe_label('bgperf/bird:latest') is None

    def test_label_reads_back_what_was_stored(self, monkeypatch):
        monkeypatch.setattr(base.dckr, 'images', lambda: [
            {'RepoTags': ['bgperf/bird:latest'],
             'Labels': {base.RECIPE_LABEL_KEY: 'abc123'}}])
        assert base.img_recipe_label('bgperf/bird:latest') == 'abc123'

    def test_status_is_unknown_with_no_stored_label(self, monkeypatch):
        '''Built before this label existed -- there is nothing to compare, so
        this must not read as 'ok': an unverifiable image is not a current one.
        '''
        monkeypatch.setattr(base, 'img_recipe_label', lambda tag, images=None: None)
        status, current = BIRD.recipe_status('2.19.2')
        assert status == 'unknown'
        assert current == BIRD.current_recipe_hash('2.19.2')

    def test_status_is_ok_when_the_label_matches(self, monkeypatch):
        current = BIRD.current_recipe_hash('2.19.2')
        monkeypatch.setattr(base, 'img_recipe_label', lambda tag, images=None: current)
        assert BIRD.recipe_status('2.19.2') == ('ok', current)

    def test_status_is_stale_when_the_recipe_moved_on(self, monkeypatch):
        monkeypatch.setattr(base, 'img_recipe_label',
                            lambda tag, images=None: 'not-the-current-hash')
        status, current = BIRD.recipe_status('2.19.2')
        assert status == 'stale'
        assert current != 'not-the-current-hash'

    def test_the_label_is_hashed_before_the_operators_proxy_is_spliced_in(self, monkeypatch):
        '''An operator's http_proxy/https_proxy must not change the hash, or a
        machine's own proxy settings would manufacture staleness that has
        nothing to do with the recipe.
        '''
        captured = {}

        def fake_build(fileobj, rm, tag, decode, nocache, pull, buildargs, labels):
            captured['labels'] = labels
            return iter([])

        monkeypatch.setattr(base.dckr, 'build', fake_build)
        monkeypatch.setattr(base, 'img_exists', lambda tag: False)
        monkeypatch.setenv('http_proxy', 'http://proxy.example:3128')
        dockerfile = 'FROM scratch\nRUN true\n'

        class Dummy(base.Container):
            pass

        Dummy.build_dockerfile(dockerfile, force=False, tag='bgperf/x:latest')
        assert captured['labels'] == {base.RECIPE_LABEL_KEY: base.recipe_hash(dockerfile)}

    def test_the_proxy_reaches_every_build_stage(self, monkeypatch):
        """A multi-stage recipe fetches in its build stage, and each stage
        starts with a clean environment: splicing the proxy after only the
        last FROM left `go mod download` in the sink's build stage without it.
        """
        captured = {}

        def fake_build(fileobj, **kwargs):
            captured['dockerfile'] = fileobj.read().decode('utf-8')
            return iter([])

        monkeypatch.setattr(base.dckr, 'build', fake_build)
        monkeypatch.setattr(base, 'img_exists', lambda tag: False)
        monkeypatch.setenv('http_proxy', 'http://proxy.example:3128')

        class Dummy(base.Container):
            pass

        Dummy.build_dockerfile('FROM golang AS build\nRUN fetch\nFROM debian\nCOPY --from=build /x /x\n',
                               force=False, tag='bgperf/x:latest')
        lines = captured['dockerfile'].split('\n')
        env = 'ENV http_proxy http://proxy.example:3128'
        assert lines[:5] == ['FROM golang AS build', env, 'RUN fetch', 'FROM debian', env]

    def test_labels_are_withheld_below_the_api_version_that_supports_them(self, monkeypatch):
        '''docker-py raises InvalidVersion for `labels` below API 1.23
        (~Engine 1.11) -- older than the 1.9.0 doctor()'s own version check
        still accepts. A build on an old daemon must still succeed; it just
        cannot carry the label, same as one built before this feature shipped.
        '''
        captured = {}

        def fake_build(**kwargs):
            captured.update(kwargs)
            return iter([])

        monkeypatch.setattr(base.dckr, 'build', fake_build)
        monkeypatch.setattr(base.dckr, '_version', '1.20')
        monkeypatch.setattr(base, 'img_exists', lambda tag: False)

        class Dummy(base.Container):
            pass

        Dummy.build_dockerfile('FROM scratch\nRUN true\n', force=False, tag='bgperf/x:latest')
        assert 'labels' not in captured

    def test_labels_are_sent_at_or_above_the_api_version_that_supports_them(self, monkeypatch):
        captured = {}

        def fake_build(**kwargs):
            captured.update(kwargs)
            return iter([])

        monkeypatch.setattr(base.dckr, 'build', fake_build)
        monkeypatch.setattr(base.dckr, '_version', '1.23')
        monkeypatch.setattr(base, 'img_exists', lambda tag: False)
        dockerfile = 'FROM scratch\nRUN true\n'

        class Dummy(base.Container):
            pass

        Dummy.build_dockerfile(dockerfile, force=False, tag='bgperf/x:latest')
        assert captured['labels'] == {base.RECIPE_LABEL_KEY: base.recipe_hash(dockerfile)}

    def test_an_override_dockerfiles_hash_moves_with_its_resolved_ref(self, tmp_path, monkeypatch):
        '''An override Dockerfile is the same text for every version routed
        through it -- only BGPERF_REF/BGPERF_VERSION vary, as buildargs, so
        the text alone is blind to a resolve_ref() change. That is exactly
        the "recipe changed" case this mechanism exists to catch.
        '''
        d = tmp_path / 'dockerfiles' / 'frr_c'
        d.mkdir(parents=True)
        (d / '10.dockerfile').write_text('FROM scratch\nARG BGPERF_REF\n')
        monkeypatch.setattr(base, 'REPO_ROOT', tmp_path)

        before = FRRoutingCompiled.current_recipe_hash('10.1')

        class RefMovedOn(FRRoutingCompiled):
            @classmethod
            def resolve_ref(cls, version):
                return 'a-different-ref'

        after = RefMovedOn.current_recipe_hash('10.1')
        assert before != after

    def test_the_stored_label_for_an_override_build_matches_current_recipe_hash(
            self, tmp_path, monkeypatch):
        '''build_version() passes BGPERF_REF/BGPERF_VERSION as buildargs for
        an override Dockerfile; current_recipe_hash() has to fold in the
        same pair the same way, or a real build and its own status check
        would permanently disagree.
        '''
        d = tmp_path / 'dockerfiles' / 'frr_c'
        d.mkdir(parents=True)
        (d / '10.dockerfile').write_text('FROM scratch\nARG BGPERF_REF\n')
        monkeypatch.setattr(base, 'REPO_ROOT', tmp_path)
        monkeypatch.setattr(base, 'img_exists', lambda tag: False)

        captured = {}

        def fake_build(fileobj, rm, tag, decode, nocache, pull, buildargs, labels):
            captured['labels'] = labels
            return iter([])

        monkeypatch.setattr(base.dckr, 'build', fake_build)
        FRRoutingCompiled.build_version('10.1')
        expected = FRRoutingCompiled.current_recipe_hash('10.1')
        assert captured['labels'] == {base.RECIPE_LABEL_KEY: expected}

    def test_current_recipe_hash_resolves_the_override_only_once(self, monkeypatch):
        '''render_dockerfile()'s `_override` distinguishes "not passed" from
        "resolved to None" with a sentinel, not None -- a version with no
        override *is* None, and confusing the two meant current_recipe_hash()
        silently re-probed the filesystem for every version with no override,
        i.e. every version of every daemon today.
        '''
        calls = []

        def counting(cls, version=None):
            calls.append(version)
            return None

        monkeypatch.setattr(BIRD, 'dockerfile_override', classmethod(counting))
        BIRD.current_recipe_hash('2.19.2')
        assert calls == ['2.19.2']


class TestCheckableVersions:
    '''checkable_versions() is shared by doctor() and images() so the rule
    for which built versions get a recipe check cannot read differently
    between the two.
    '''

    class _Daemon:
        VERSIONS = ()

    def test_a_version_from_VERSIONS_is_checkable(self):
        class Daemon(self._Daemon):
            VERSIONS = ('8.5', '9.1')
        assert bgperf2.checkable_versions(Daemon, ['8.5']) == {'8.5': '8.5'}

    def test_latest_is_checkable_with_a_none_version(self):
        assert bgperf2.checkable_versions(self._Daemon, ['latest']) == {'latest': None}

    def test_a_built_tag_outside_versions_is_left_out(self):
        '''sanitize_tag() is lossy, so a built tag with no matching VERSIONS
        entry has no trustworthy version string to check it against.
        '''
        class Daemon(self._Daemon):
            VERSIONS = ('8.5',)
        assert bgperf2.checkable_versions(Daemon, ['8.5', 'deadbeef']) == {'8.5': '8.5'}

    def test_two_versions_that_sanitize_the_same_are_both_excluded(self):
        '''Ambiguous is not the same as absent -- trusting whichever one a
        dict comprehension happened to keep last would check the wrong ref.
        '''
        class Daemon(self._Daemon):
            VERSIONS = ('stable/10.1', 'stable_10.1')
        assert bgperf2.checkable_versions(Daemon, ['stable_10.1']) == {}

    def test_a_version_repeated_verbatim_is_not_ambiguous(self):
        '''A literal duplicate is redundancy, not a collision between two
        different answers -- excluding it on the strength of matching itself
        would silently drop the version from every drift check.
        '''
        class Daemon(self._Daemon):
            VERSIONS = ('8.5', '8.5')
        assert bgperf2.checkable_versions(Daemon, ['8.5']) == {'8.5': '8.5'}

    def test_a_version_that_sanitizes_to_latest_still_means_the_unversioned_tag(self):
        '''sanitize_tag() falls back to 'latest' for a string with no
        tag-safe characters left (e.g. '---', not '///', which becomes
        '___'); that is a real collision in Docker too, since it is the same
        image_tag(), so 'latest' must still mean the unversioned build here
        rather than checking it against a version's own recipe.
        '''
        class Daemon(self._Daemon):
            VERSIONS = ('---',)
        assert bgperf2.checkable_versions(Daemon, ['latest']) == {'latest': None}


class TestImagesCaching:
    '''doctor()/images() fetch dckr.images() once and thread it through, so
    a health check does not turn into dozens of Docker API round trips.
    '''

    def _forbid_docker(self, monkeypatch):
        def boom():
            raise AssertionError('dckr.images() was called despite a passed list')
        monkeypatch.setattr(base.dckr, 'images', boom)

    def test_img_exists_uses_the_passed_list(self, monkeypatch):
        self._forbid_docker(monkeypatch)
        images = [{'RepoTags': ['bgperf/bird:latest']}]
        assert base.img_exists('bgperf/bird:latest', images) is True
        assert base.img_exists('bgperf/bird:9.9', images) is False

    def test_img_recipe_label_uses_the_passed_list(self, monkeypatch):
        self._forbid_docker(monkeypatch)
        images = [{'RepoTags': ['bgperf/bird:latest'],
                   'Labels': {base.RECIPE_LABEL_KEY: 'abc'}}]
        assert base.img_recipe_label('bgperf/bird:latest', images) == 'abc'

    def test_built_versions_uses_the_passed_list(self, monkeypatch):
        self._forbid_docker(monkeypatch)
        images = [{'RepoTags': ['bgperf/bird:2.19.2']}]
        assert BIRD.built_versions(images) == ['2.19.2']

    def test_recipe_status_uses_the_passed_list(self, monkeypatch):
        self._forbid_docker(monkeypatch)
        current = BIRD.current_recipe_hash('2.19.2')
        images = [{'RepoTags': [BIRD.image_tag('2.19.2')],
                   'Labels': {base.RECIPE_LABEL_KEY: current}}]
        assert BIRD.recipe_status('2.19.2', images) == ('ok', current)
