# Copyright (C) 2016 Nippon Telegraph and Telephone Corporation.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from base import *
import yaml
import json

class GoBGPNeighborReadError(Exception):
    """`gobgp neighbor -j` did not answer with a list of neighbours.

    Its own errors come back JSON-encoded, so a failed read parses cleanly into
    a `str` and only becomes a TypeError once something indexes it. Naming it
    here keeps that diagnosis where the evidence is.
    """


class GoBGP(Container):

    CONTAINER_NAME = None
    GUEST_DIR = '/root/config'
    IMAGE_REPO = 'bgperf/gobgp'
    DAEMON_BINARY = '/go/bin/gobgpd'
    # No release list: GoBGP is only the monitor and the export receivers now,
    # which run the unversioned image. Versioned builds existed to benchmark it
    # as a target, which was dropped on 2026-09-29.
    VERSIONS = ()
    DEFAULT_REF = 'master'

    def __init__(self, host_dir, conf, image='bgperf/gobgp'):
        super(GoBGP, self).__init__(self.CONTAINER_NAME, image, host_dir, self.GUEST_DIR, conf)

    # On the daemon base class rather than GoBGPTarget so the monitor -- which
    # is a GoBGP, not a target -- can report its version too. It is the
    # instrument every timing in the results is read from, so which build it
    # was matters as much as the target's.
    def get_version_cmd(self):
        return "gobgpd --version"

    def exec_version_cmd(self):
        ret = (super().exec_version_cmd() or '').strip()
        m = re.search(r'gobgpd version (\S+)', ret)
        if not m:
            raise VersionUnavailable(
                'unexpected output from `gobgpd --version`: {0!r}'.format(ret))
        return m.group(1)

    @classmethod
    def resolve_ref(cls, version):
        '''GoBGP tags releases as v<version>; branches pass through.'''
        if not version:
            return cls.DEFAULT_REF
        version = str(version).strip()
        if re.fullmatch(r'\d+(\.\d+)*', version):
            return 'v{0}'.format(version)
        return version

    # Old GoBGP releases need the Go toolchain they were written against;
    # 'golang:latest' stops working eventually, so pin per series when it does.
    BUILD_VARS = {'base_image': 'golang:latest'}
    VERSION_BUILD_VARS = (
        # 4.12.0's go.mod needs go >= 1.25, and GOTOOLCHAIN=local refuses the
        # local golang:latest when it is a stale 1.24 (2026-12-08).
        (lambda v: str(v).strip().removeprefix('v').startswith('4.'), {'base_image': 'golang:1.25'}),
    )

    @classmethod
    def build_image(cls, force=False, tag=None, checkout=None, nocache=False, version=None):
        # The checkout used to be interpolated into a string with no placeholder,
        # so every build silently produced master regardless of the ref asked for.
        tag = tag or cls.image_tag()
        v = cls.build_vars(version)
        v['ref'] = checkout or v['ref']
        cls.dockerfile = '''
FROM {base_image}
WORKDIR /root
RUN git clone https://github.com/osrg/gobgp.git && cd gobgp && git checkout {ref} && go mod download
RUN cd gobgp && go install ./cmd/gobgpd
RUN cd gobgp && go install ./cmd/gobgp
RUN rm -rf /root/gobgp && cp /go/bin/gobgp /root/gobgp
'''.format(**v)
        super(GoBGP, cls).build_image(force, tag, nocache=nocache)


# Not a selectable target any more (see bgperf2.TARGET_CLASSES). Kept because
# RustyBGPTarget speaks the same config format and inherits this writer and
# neighbour reader.
class GoBGPTarget(GoBGP, Target):

    CONTAINER_NAME = 'bgperf_gobgp_target'
    CONFIG_FILE_NAME = 'gobgpd.conf'
    DYNAMIC_NEIGHBORS = True

    def write_config(self):

        config = {}
        config['global'] = {
            'config': {
                'as': self.conf['as'],
                'router-id': self.conf['router-id']
            },
        }
        if 'policy' in self.scenario_global_conf:
            config['policy-definitions'] = []
            config['defined-sets'] = {
                    'prefix-sets': [],
                    'bgp-defined-sets': {
                        'as-path-sets': [],
                        'community-sets': [],
                        'ext-community-sets': [],
                    },
            }
            for k, v in self.scenario_global_conf['policy'].items():
                conditions = {
                    'bgp-conditions': {},
                }
                for i, match in enumerate(v['match']):
                    n = '{0}_match_{1}'.format(k, i)
                    if match['type'] == 'prefix':
                        config['defined-sets']['prefix-sets'].append({
                            'prefix-set-name': n,
                            'prefix-list': [{'ip-prefix': p} for p in match['value']]
                        })
                        conditions['match-prefix-set'] = {'prefix-set': n}
                    elif match['type'] == 'as-path':
                        config['defined-sets']['bgp-defined-sets']['as-path-sets'].append({
                            'as-path-set-name': n,
                            'as-path-list': match['value'],
                        })
                        conditions['bgp-conditions']['match-as-path-set'] = {'as-path-set': n}
                    elif match['type'] == 'community':
                        config['defined-sets']['bgp-defined-sets']['community-sets'].append({
                            'community-set-name': n,
                            'community-list': match['value'],
                        })
                        conditions['bgp-conditions']['match-community-set'] = {'community-set': n}
                    elif match['type'] == 'ext-community':
                        config['defined-sets']['bgp-defined-sets']['ext-community-sets'].append({
                            'ext-community-set-name': n,
                            'ext-community-list': match['value'],
                        })
                        conditions['bgp-conditions']['match-ext-community-set'] = {'ext-community-set': n}

                config['policy-definitions'].append({
                    'name': k,
                    'statements': [{'name': k, 'conditions': conditions, 'actions': {'route-disposition': True}}],
                })


        def gen_neighbor_config(n):
            c = {'config': {'neighbor-address': n['local-address'], 'peer-as': n['as']},
                 'transport': {'config': {'local-address': self.conf['local-address']}},
                 #'route-server': {'config': {'route-server-client': True}}
                 }
            if 'filter' in n:
                a = {}
                if 'in' in n['filter']:
                    a['import-policy-list'] = n['filter']['in']
                    a['default-import-policy'] = 'accept-route'
                if 'out' in n['filter']:
                    a['export-policy-list'] = n['filter']['out']
                    a['default-export-policy'] = 'accept-route'
                c['apply-policy'] = {'config': a}
            return c

        if self.DYNAMIC_NEIGHBORS:
            config['peer-groups'] = [{'config': {'peer-group-name': 'everything'}, 'timers': {'config': {'hold-time': 90}}}]
            config['dynamic-neighbors'] = [{'config': {'prefix': '10.0.0.0/8', 'peer-group': 'everything'}}]
        else:
            config['neighbors'] = [gen_neighbor_config(n)
                                   for n in self.scenario_neighbors(sort=False)]
        with open('{0}/{1}'.format(self.host_dir, self.CONFIG_FILE_NAME), 'w') as f:
            f.write(yaml.dump(config, default_flow_style=False))
        return config

    def get_startup_cmd(self):
        return '\n'.join(
            ['#!/bin/bash',
             'ulimit -n 65536',
             'gobgpd -t yaml -f {guest_dir}/{config_file_name} -l {debug_level} > {guest_dir}/gobgpd.log 2>&1']
        ).format(
            guest_dir=self.guest_dir,
            config_file_name=self.CONFIG_FILE_NAME,
            debug_level='info')

    def get_neighbors_state(self):
        neighbors_accepted = {}
        neighbors_received = {}
        neighbor_received_output = self.local("/root/gobgp neighbor -j")
        if neighbor_received_output:
            neighbor_received_output = json.loads(decode_cli_output(
                neighbor_received_output, container=self.name,
                cmd='/root/gobgp neighbor -j'))
        else:
            # An empty read is not an empty fleet. Falling through left this as
            # the original `bytes`, which iterates as nothing, so every peer
            # silently vanished from the sample for that poll.
            raise GoBGPNeighborReadError(
                '{0}: `gobgp neighbor -j` returned nothing'.format(self.name))

        # `gobgp neighbor -j` does not always answer with an array. Under load
        # it emits its *error* as a JSON string, and a string iterates as
        # characters -- so `neighbor['state']` two lines down raised
        # "TypeError: string indices must be integers" from inside a sampler
        # thread that had no guard, killing it for the rest of the run. What
        # that cost is in `Container.neighbor_stats()`: the campaign's
        # `rustybgp default` cell at 50 x 100,000 was published FAILED after
        # 2194s while the target held all 5,000,000 routes and the monitor had
        # every one of them. Measured again with the read guarded: the same
        # cell converges in 133s having hit this exactly once.
        #
        # So the shape is checked where it is known, and the failure names
        # itself and quotes what came back. A parser that lets a bad payload
        # become a TypeError three frames away is a parser that gets diagnosed
        # as whatever the caller was doing.
        if not isinstance(neighbor_received_output, list):
            raise GoBGPNeighborReadError(
                '{0}: `gobgp neighbor -j` returned {1}, not a list of '
                'neighbours: {2!r}'.format(
                    self.name, type(neighbor_received_output).__name__,
                    str(neighbor_received_output)[:200]))

        for neighbor in neighbor_received_output:
            if not isinstance(neighbor, dict):
                raise GoBGPNeighborReadError(
                    '{0}: `gobgp neighbor -j` returned a {1} where a neighbour '
                    'was expected: {2!r}'.format(
                        self.name, type(neighbor).__name__, str(neighbor)[:200]))
            if 'afi_safis' in neighbor and 'accepted' in neighbor['afi_safis'][0]['state']:
                neighbors_accepted[neighbor['state']['neighbor_address']] = neighbor['afi_safis'][0]['state']['accepted']
            else:
                neighbors_accepted[neighbor['state']['neighbor_address']] = 0

            if 'afi_safis' in neighbor and 'received' in neighbor['afi_safis'][0]['state']:
                neighbors_received[neighbor['state']['neighbor_address']] = neighbor['afi_safis'][0]['state']['received']
            else:
                neighbors_received[neighbor['state']['neighbor_address']] = 0

        return neighbors_received, neighbors_accepted

## Caveats
#   I don't think accepting policy is configured correctly. it 
#    doesn't seem to be applied to the neighobr