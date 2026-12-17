import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cloneparity.oci_executor import create_args, execute, validate_executor


def config():
    return dict(kind='docker-linux', image='python@sha256:' + 'a'*64,
                docker_path='/usr/bin/docker', memory_mib=512, work_mib=128, cpus=1, pids=64)


class ExecutorTests(unittest.TestCase):
    def test_pinned_policy_only(self):
        self.assertEqual(validate_executor(config()), config())
        for key, value in [('image','python:latest'),('image','--privileged'),('docker_path','docker'),
                           ('memory_mib',True),('work_mib',512),('pids',0)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_executor(dict(config(), **{key:value}))
        with self.assertRaises(ValueError):
            validate_executor(dict(config(), privileged=True))

    def test_create_args_never_expand_candidate_arguments(self):
        with tempfile.TemporaryDirectory() as d:
            command = ['python', '-c', 'print("$(host command)")', '--privileged']
            args = create_args(config(), d, 'fixture', command)
            self.assertEqual(args[-len(command):], command)
            options = args[:args.index(config()['image'])]
            for option in ('--network=none','--read-only','--cap-drop=ALL','--pull=never',
                           '--security-opt=no-new-privileges=true','--user=65532:65532'):
                self.assertIn(option, options)
            self.assertNotIn('--privileged', options)
            self.assertEqual(options.count('--mount'), 1)
            mount = options[options.index('--mount')+1]
            self.assertIn('target=/input,readonly,bind-recursive=disabled', mount)
            self.assertNotIn('docker.sock', mount)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux executor')
    def test_daemon_state_and_cleanup_are_required(self):
        for status, cleanup, expected in [(0,0,0),(1,0,1),(0,1,125)]:
            with self.subTest(status=status, cleanup=cleanup), tempfile.TemporaryDirectory() as d:
                calls = []
                def fake(args, **kw):
                    calls.append(args)
                    self.assertNotIn('DOCKER_HOST', kw['env'])
                    self.assertEqual(args[4], 'unix:///var/run/docker.sock')
                    action = args[5]
                    if action == 'image': return subprocess.CompletedProcess(args,0,b'null')
                    if action == 'create': return subprocess.CompletedProcess(args,0,b'b'*64)
                    if action == 'start': return subprocess.CompletedProcess(args,status)
                    if action == 'inspect':
                        return subprocess.CompletedProcess(args,0,json.dumps(dict(Status='exited',OOMKilled=False,Error='',ExitCode=status)).encode())
                    if action == 'rm': return subprocess.CompletedProcess(args,cleanup)
                    raise AssertionError(action)
                with patch.dict(os.environ, {'DOCKER_HOST':'tcp://untrusted'}):
                    self.assertEqual(execute(config(), ['python','probe.py'], d, 10, runner=fake), expected)
                self.assertEqual([x[5] for x in calls], ['image','create','start','inspect','rm'])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux executor')
    def test_timeout_removes_container_and_volume_image_refused(self):
        with tempfile.TemporaryDirectory() as d:
            calls=[]
            def fake(args, **kw):
                action=args[5]; calls.append(action)
                if action=='image': return subprocess.CompletedProcess(args,0,b'null')
                if action=='create': return subprocess.CompletedProcess(args,0,b'b'*64)
                if action=='start': raise subprocess.TimeoutExpired(args, 1)
                if action=='rm': return subprocess.CompletedProcess(args,0)
                raise AssertionError(action)
            self.assertEqual(execute(config(), ['python','probe.py'], d, 1, runner=fake),125)
            self.assertEqual(calls,['image','create','start','rm'])
            calls.clear()
            def create_timeout(args, **kw):
                action=args[5]; calls.append(action)
                if action=='image': return subprocess.CompletedProcess(args,0,b'null')
                if action=='create': raise subprocess.TimeoutExpired(args, 1)
                if action=='rm': return subprocess.CompletedProcess(args,0)
                raise AssertionError(action)
            self.assertEqual(execute(config(), ['python','probe.py'], d, 1, runner=create_timeout),125)
            self.assertEqual(calls,['image','create','rm'])
            def volume(args, **kw):
                self.assertEqual(args[5],'image')
                return subprocess.CompletedProcess(args,0,b'{"/data":{}}')
            self.assertEqual(execute(config(), ['python','probe.py'], d, 1, runner=volume),125)


if __name__ == '__main__':
    unittest.main()
