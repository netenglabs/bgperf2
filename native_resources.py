# Copyright (C) 2026 bgperf2 contributors. Apache-2.0.
"""Attempt-scoped Docker inventory and evidence used by diagnostics and cleanup."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re

ATTEMPT = re.compile(r'bgperf_bench_[0-9a-f]{32}')
DOCKER_ID = re.compile(r'[0-9a-f]{64}')
OWNER_LABEL = 'org.bgperf2.native-attempt'
LOG_LIMIT = 128 * 1024**2
LEASE = 'artifact-directory/v1'


@contextmanager
def lease(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Native controller or recovery is active; resources retained') from None
        yield
    finally:
        os.close(fd)


def inspect_owned(client, cid, attempt, work, require_label):
    if not DOCKER_ID.fullmatch(cid):
        raise ValueError('Invalid native container ID')
    detail = client.inspect_container(cid)
    name = detail['Name'].removeprefix('/')
    owner = (detail.get('Config', {}).get('Labels') or {}).get(OWNER_LABEL)
    if ((require_label and owner != attempt) or owner not in (None, attempt) or detail['Id'] != cid or not name.startswith(attempt + '_')
            or not any(m.get('Type') == 'bind' and Path(m['Source']).parent == work
                       for m in detail['Mounts'])):
        raise ValueError('Native container name, ID or attempt work mount differs: ' + cid)
    return detail


def checked_network(client, nid, attempt, container_ids, require_label):
    detail = client.inspect_network(nid)
    owner = (detail.get('Labels') or {}).get(OWNER_LABEL)
    if ((require_label and owner != attempt) or owner not in (None, attempt) or detail['Name'] != attempt + '-br' or detail['Id'] != nid
            or detail['Driver'] != 'bridge' or set(detail['Containers']) - container_ids):
        raise ValueError('Shared or ambiguous native network retained')
    return detail


def inventory(client, attempt, work, require_label):
    if not ATTEMPT.fullmatch(attempt) or work.name != attempt:
        raise ValueError('Invalid native attempt or work directory')
    containers = {}
    for row in client.containers(all=True):
        if ((row.get('Labels') or {}).get(OWNER_LABEL) == attempt or
                any(name.removeprefix('/').startswith(attempt + '_') for name in row['Names'])):
            cid = row['Id']
            containers[cid] = inspect_owned(client, cid, attempt, work, require_label)
    if containers and not work.is_dir():
        raise ValueError('Native attempt work directory unavailable; resources retained')
    networks = {}
    for row in client.networks():
        if row['Name'] != attempt + '-br' and (row.get('Labels') or {}).get(OWNER_LABEL) != attempt:
            continue
        nid = row['Id']
        if row['Name'] != attempt + '-br' or not DOCKER_ID.fullmatch(nid) or networks:
            raise ValueError('Ambiguous native network identity')
        detail = checked_network(client, nid, attempt, containers.keys(), require_label)
        # Older native bridges predate the owner label. An attached container
        # whose name and bind mount both attest the attempt supplies the link.
        owner = (detail.get('Labels') or {}).get(OWNER_LABEL)
        if owner is None and not detail['Containers']:
            # Docker can retain the network ID in a stopped container's
            # network settings even after its endpoint disappears.
            attached = any((c.get('NetworkSettings', {}).get('Networks') or {})
                           .get(detail['Name'], {}).get('NetworkID') == nid
                           for c in containers.values())
            if not attached:
                raise ValueError('Native network ownership unavailable; retained')
        networks[nid] = detail
    return containers, networks


def capture_log(client, cid, path):
    digest = hashlib.sha256()
    with path.open('xb') as stream:
        size = 0
        for chunk in client.logs(cid, stdout=True, stderr=True, stream=True,
                                 follow=False, timestamps=True):
            size += len(chunk)
            if size > LOG_LIMIT:
                raise ValueError('Container log exceeds 128 MiB preservation bound; retained')
            digest.update(chunk)
            stream.write(chunk)
        stream.flush()
        os.fsync(stream.fileno())
    return digest.hexdigest()


def save_record(engine, path, document):
    engine.atomic_write_json(str(path), document)
    data = path.read_bytes()
    if json.loads(data) != document:
        raise ValueError('Native record readback differs; resources retained')
    return hashlib.sha256(data).hexdigest()


def verify_capture(engine, directory, attempt, expected):
    save_record(engine, directory / 'preserved.json', dict(attempt_id=attempt, files=expected))
    for name, checksum in expected.items():
        with (directory / name).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != checksum:
                raise ValueError('Native preservation readback failed; objects retained')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def remove_owned(client, attempt, work, containers, networks, *, force, require_label):
    # Recheck shared-network membership and each ID before removal. A stopped container
    # may have detached from its bridge, so keep its original verified network ID.
    for nid in networks:
        checked_network(client, nid, attempt, containers.keys(), require_label)
    for cid in containers:
        inspect_owned(client, cid, attempt, work, require_label)
        client.remove_container(cid, force=force)
    for nid in networks:
        checked_network(client, nid, attempt, set(), require_label)
        client.remove_network(nid)


def preserve(engine, attempt, work, destination, *, stop, require_label):
    """Snapshot owned inspect and logs; recovery stops first to capture final logs."""
    client = engine.dckr
    containers, networks = inventory(client, attempt, work, require_label)
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    hashes = {'networks.json': save_record(engine, destination / 'networks.json', list(networks.values()))}
    for cid, before in containers.items():
        hashes[cid + '.before.json'] = save_record(engine, destination / (cid + '.before.json'), before)
        if stop and before['State']['Running']:
            inspect_owned(client, cid, attempt, work, require_label)
            client.stop(cid, timeout=10)
        after = inspect_owned(client, cid, attempt, work, require_label)
        if stop and after['State']['Running']:
            raise ValueError('Owned container did not stop; retained')
        hashes[cid + '.json'] = save_record(engine, destination / (cid + '.json'), after)
        hashes[cid + '.log'] = capture_log(client, cid, destination / (cid + '.log'))
    verify_capture(engine, destination, attempt, hashes)
    from native_mrt import flush_outputs
    flush_outputs(destination)
    if stop:
        remove_owned(client, attempt, work, containers, networks, force=False, require_label=require_label)
        remaining = inventory(client, attempt, work, require_label)
        if any(remaining):
            raise ValueError('Owned native resources remain')
        engine.atomic_write_json(str(destination / 'completed.json'),
                                 dict(attempt_id=attempt, status='completed'))
    return containers, networks
