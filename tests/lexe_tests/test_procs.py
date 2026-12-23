from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from lexe.config import CLIOpts
from lexe.procs import docker_client_env, ssh, sub_run


class TestSsh:
    def test_quotes_remote_command(self, tmp_path):
        key_fpath = tmp_path / 'id-test'
        key_fpath.write_text('test')

        with patch(
            'lexe.procs.sub_run',
            return_value=CompletedProcess(('ssh',), 0, stdout='', stderr=''),
        ) as mock_sub_run:
            ssh(
                'demo-vm.exe.xyz',
                'printf',
                'hello world',
                '$HOME',
                opts=CLIOpts(ssh_ident_fpath=key_fpath),
            )

        mock_sub_run.assert_called_once_with(
            'ssh',
            args=(
                '-o',
                'IdentitiesOnly=yes',
                '-o',
                'IdentityAgent=none',
                '-i',
                key_fpath,
                'demo-vm.exe.xyz',
                "printf 'hello world' '$HOME'",
            ),
        )

    def test_requests_tty_when_asked(self):
        with patch(
            'lexe.procs.sub_run',
            return_value=CompletedProcess(('ssh',), 0, stdout='', stderr=''),
        ) as mock_sub_run:
            ssh(
                'demo-vm.exe.xyz',
                'bash',
                opts=CLIOpts(no_ssh_host_key_check=True),
                tty=True,
            )

        assert mock_sub_run.call_args.kwargs['args'] == (
            '-t',
            '-o',
            'StrictHostKeyChecking=no',
            '-o',
            'UserKnownHostsFile=/dev/null',
            'demo-vm.exe.xyz',
            'bash',
        )

    @pytest.mark.parametrize('destination', ['exe.dev', 'demo-vm.exe.xyz'])
    def test_inherits_config_by_default(self, destination):
        with patch('lexe.procs.sub_run') as run:
            ssh(destination, 'true', opts=CLIOpts())

        run.assert_called_once_with('ssh', args=(destination, 'true'))

    def test_vm_opt_out_does_not_apply_to_control_plane(self, tmp_path):
        key_fpath = tmp_path / 'test-key'
        opts = CLIOpts(ssh_ident_fpath=key_fpath, no_ssh_host_key_check=True)
        with patch('lexe.procs.sub_run') as run:
            ssh('exe.dev', 'ls', opts=opts)

        run.assert_called_once_with(
            'ssh',
            args=(
                '-o',
                'IdentitiesOnly=yes',
                '-o',
                'IdentityAgent=none',
                '-i',
                key_fpath,
                'exe.dev',
                'ls',
            ),
        )


class TestDockerClientEnv:
    def test_inherits_env_by_default(self):
        with docker_client_env('demo-vm.exe.xyz', CLIOpts()) as env:
            assert env == {}

    @pytest.mark.parametrize(
        ('ssh_args', 'apply_overrides'),
        [
            (('-o ConnectTimeout=30', '-T', '--', 'demo-vm.exe.xyz', 'docker'), True),
            (('-o', 'ControlMaster=auto', '-f', '-N', 'demo-vm.exe.xyz'), True),
            (('-o', 'ControlMaster=auto', 'demo-vm.exe.xyz', '-O', 'exit'), True),
            (('-lremote', '--', 'demo-vm.exe.xyz', 'docker'), True),
            (('-i', 'demo-vm.exe.xyz', 'other.exe.xyz', 'demo-vm.exe.xyz'), False),
            (('--future-ssh-option', 'demo-vm.exe.xyz'), False),
            (('exe.dev', 'demo-vm.exe.xyz'), False),
        ],
    )
    def test_scopes_and_quotes_overrides(self, tmp_path, ssh_args, apply_overrides):
        bin_dpath = tmp_path / 'original bin'
        bin_dpath.mkdir()
        ssh_fpath = bin_dpath / 'ssh'
        ssh_fpath.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        ssh_fpath.chmod(0o700)
        key_fpath = tmp_path / "test key 'quoted'"
        opts = CLIOpts(ssh_ident_fpath=key_fpath, no_ssh_host_key_check=True)

        with (
            patch.dict('os.environ', {'PATH': str(bin_dpath)}),
            docker_client_env('demo-vm.exe.xyz', opts) as env,
        ):
            wrapper_dpath, original_path = env['PATH'].split(':', 1)
            assert original_path == str(bin_dpath)
            result = sub_run('ssh', *ssh_args, env=env, capture=True)

        assert not Path(wrapper_dpath).exists()
        expected = []
        if apply_overrides:
            expected = [
                '-o',
                'StrictHostKeyChecking=no',
                '-o',
                'UserKnownHostsFile=/dev/null',
                '-o',
                'IdentitiesOnly=yes',
                '-o',
                'IdentityAgent=none',
                '-i',
                str(key_fpath),
            ]
        assert result.stdout.splitlines() == [*expected, *ssh_args]
