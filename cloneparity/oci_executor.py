"""Experimental Linux Docker executor for a controller-reviewed commit gate.

This file is invoked by absolute path with Python isolated mode. It imports
no candidate code on the host. A disposable trusted runner is still required.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

IMAGE = re.compile(r'[a-z0-9][a-z0-9._:/-]{0,255}@sha256:[0-9a-f]{64}')
SETUP = 'cp -R /input/. /work/ && cd /work && exec "$@"'
KEYS = {'kind', 'image', 'docker_path', 'memory_mib', 'work_mib', 'cpus', 'pids'}


def validate_executor(value):
    if not isinstance(value, dict) or set(value) != KEYS or value['kind'] != 'docker-linux':
        raise ValueError('invalid executor policy fields')
    if not isinstance(value['image'], str) or not IMAGE.fullmatch(value['image']):
        raise ValueError('executor requires a digest-pinned image')
    docker = value['docker_path']
    if (not isinstance(docker, str) or not docker.startswith('/') or len(docker) > 1024
            or any(ord(c) < 32 or ord(c) == 127 for c in docker)):
        raise ValueError('executor requires an absolute trusted Docker executable')
    for key, low, high in [('memory_mib', 128, 65536), ('work_mib', 32, 32768),
                           ('cpus', 1, 64), ('pids', 16, 4096)]:
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError('executor resource limit out of range: ' + key)
    if value['work_mib'] >= value['memory_mib']:
        raise ValueError('workspace tmpfs must be smaller than the memory limit')
    return dict(value)


def create_args(config, source, name, command):
    cfg = validate_executor(config)
    source = str(Path(source).resolve())
    if any(c in source for c in ',\r\n"') or not Path(source).is_dir():
        raise ValueError('unsupported source bind path')
    if not command or not all(isinstance(s, str) and '\0' not in s for s in command):
        raise ValueError('invalid executor command')
    memory = str(cfg['memory_mib']) + 'm'
    work = str(cfg['work_mib']) + 'm'
    return ['create', '--pull=never', '--name', name, '--label', 'io.cloneparity.executor=pilot',
            '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges=true',
            '--user=65532:65532', '--init', '--no-healthcheck', '--restart=no', '--log-driver=none',
            '--memory=' + memory, '--memory-swap=' + memory, '--cpus=' + str(cfg['cpus']),
            '--pids-limit=' + str(cfg['pids']), '--ulimit=nofile=1024:1024',
            '--mount', 'type=bind,source=' + source + ',target=/input,readonly,bind-recursive=disabled',
            '--tmpfs', '/work:rw,exec,nosuid,nodev,uid=65532,gid=65532,mode=0700,size=' + work,
            '--tmpfs', '/tmp:rw,exec,nosuid,nodev,mode=1777,size=64m',
            '--env=HOME=/tmp', '--env=TMPDIR=/tmp', '--workdir=/work', '--entrypoint=/bin/sh',
            cfg['image'], '-c', SETUP, 'cloneparity', *command]


def execute(config, command, source, timeout, *, runner=subprocess.run):
    cfg = validate_executor(config)
    if not sys.platform.startswith('linux') or not 1 <= timeout <= 86400:
        raise ValueError('executor requires Linux and a bounded timeout')
    name = 'cp-gate-' + uuid.uuid4().hex
    args = create_args(cfg, source, name, command)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('DOCKER_')}
    # Never use an inherited remote Docker context or credentials directory.
    with tempfile.TemporaryDirectory(prefix='cp-docker-config-') as directory:
        prefix = [cfg['docker_path'], '--config', directory, '--host', 'unix:///var/run/docker.sock']
        def run(*argv, limit=15, capture=False):
            return runner(prefix + list(argv), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, env=env, timeout=limit)
        attempted_create = False
        result = 125
        try:
            # Image-declared volumes would undermine the explicitly ephemeral workspace.
            image = run('image', 'inspect', '--format={{json .Config.Volumes}}', cfg['image'], capture=True)
            if image.returncode or json.loads(image.stdout) not in (None, {}):
                return 125
            attempted_create = True
            attempted = run(*args, capture=True)
            if attempted.returncode:
                return 125
            container_id = attempted.stdout.decode('ascii').strip()
            if not re.fullmatch(r'[0-9a-f]{64}', container_id):
                return 125
            # Candidate output is deliberately discarded; only daemon state is evaluated.
            attached = run('start', '-a', container_id, limit=timeout)
            state = run('inspect', '--format={{json .State}}', container_id, capture=True)
            if state.returncode == 0:
                data = json.loads(state.stdout)
                if (isinstance(data, dict) and data.get('Status') == 'exited'
                        and data.get('OOMKilled') is False and data.get('Error') == ''
                        and type(data.get('ExitCode')) is int and 0 <= data['ExitCode'] <= 255):
                    result = 0 if attached.returncode == 0 and data['ExitCode'] == 0 else 1
        except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
            result = 125
        finally:
            # Cleanup must complete before a successful verdict is returned.
            if attempted_create:
                try:
                    if run('rm', '-f', name).returncode:
                        result = 125
                except (OSError, subprocess.SubprocessError):
                    result = 125
        return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', required=True)
    p.add_argument('--timeout', required=True, type=float)
    p.add_argument('command', nargs=argparse.REMAINDER)
    args = p.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    try:
        result = execute(json.loads(args.config), command, Path.cwd(), args.timeout)
    except (ValueError, OSError, subprocess.SubprocessError):
        result = 125
    print('CloneParity OCI result:', result)
    return result


if __name__ == '__main__':
    raise SystemExit(main())
