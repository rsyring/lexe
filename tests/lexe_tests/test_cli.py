from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
import pytest

import lexe.cli
from lexe.cli import main


class TestProvision:
    def test_command(self, tmp_path, monkeypatch):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text('project:\n  name: demo\n  vm-host: demo-vm\nservices:\n  web:\n')

        seen = {}

        class FakeProvision:
            def __init__(self, config_opts):
                seen['config_opts'] = config_opts

            def run(self):
                seen['ran'] = True

        monkeypatch.setattr(lexe.cli, 'Provision', FakeProvision)

        result = CliRunner().invoke(main, ['--config-fpath', str(config_fpath), 'provision'])

        assert result.exit_code == 0
        assert seen['ran'] is True
        assert seen['config_opts'].config.project.name == 'demo'
        assert seen['config_opts'].config.project.vm_host == 'demo-vm'
        assert seen['config_opts'].config.project.path == tmp_path


class TestDestroy:
    def test_command(self, tmp_path, monkeypatch):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text('project:\n  name: demo\n  vm-host: demo-vm\nservices:\n  web:\n')

        seen = {}

        class FakeDestroy:
            def __init__(self, config_opts):
                seen['config_opts'] = config_opts

            def run(self):
                seen['ran'] = True

        monkeypatch.setattr(lexe.cli, 'Destroy', FakeDestroy)

        result = CliRunner().invoke(main, ['--config-fpath', str(config_fpath), 'destroy'])

        assert result.exit_code == 0
        assert seen['ran'] is True
        assert seen['config_opts'].config.project.name == 'demo'
        assert seen['config_opts'].config.project.vm_host == 'demo-vm'


class TestDeploy:
    def test_command(self, tmp_path, monkeypatch):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text('project:\n  name: demo\n  vm-host: demo-vm\nservices:\n  web:\n')

        seen = {}

        class FakeDeploy:
            def __init__(self, config_opts, allow_dirty, restart_all):
                seen['config_opts'] = config_opts
                seen['allow_dirty'] = allow_dirty
                seen['restart_all'] = restart_all

            def run(self):
                seen['ran'] = True

        monkeypatch.setattr(lexe.cli, 'Deploy', FakeDeploy)

        result = CliRunner().invoke(
            main,
            ['--config-fpath', str(config_fpath), 'deploy', '--allow-dirty', '--restart-all'],
        )

        assert result.exit_code == 0
        assert seen['ran'] is True
        assert seen['config_opts'].config.project.name == 'demo'
        assert seen['config_opts'].config.project.vm_host == 'demo-vm'
        assert seen['config_opts'].config.project.path == tmp_path
        assert seen['allow_dirty'] is True
        assert seen['restart_all'] is True


class TestStatus:
    def test_command(self, tmp_path):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text('project:\n  name: demo\n  vm-host: demo-vm\nservices:\n  web:\n')

        seen = {}

        class FakeStatus:
            def __init__(self, config_opts):
                seen['config_opts'] = config_opts

            def run(self):
                seen['ran'] = True

        with patch.object(lexe.cli, 'Status', FakeStatus):
            result = CliRunner().invoke(main, ['--config-fpath', str(config_fpath), 'status'])

        assert result.exit_code == 0
        assert seen['ran'] is True
        assert seen['config_opts'].config.project.name == 'demo'
        assert seen['config_opts'].config.project.vm_host == 'demo-vm'
        assert seen['config_opts'].config.project.path == tmp_path

    @pytest.mark.parametrize(
        'old_flag',
        ['--ssh-host-key-check', '--ssh-known-hosts-manage', '--no-ssh-known-hosts-manage'],
    )
    def test_rejects_removed_ssh_flags(self, old_flag):
        result = CliRunner().invoke(main, [old_flag, 'status'])

        assert result.exit_code == 2
        assert 'No such option' in result.output
        assert old_flag in result.output

    def test_ssh_overrides_are_explicit(self, tmp_path):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text('project:\n  name: demo\n  vm-host: demo-vm\nservices:\n  web:\n')
        key_fpath = tmp_path / 'test-key'
        key_fpath.touch()
        relative_key_fpath = key_fpath.relative_to(Path.cwd(), walk_up=True)
        runner = CliRunner(env={'LEXE_SSH_KEY': None, 'LEXE_NO_SSH_HOST_KEY_CHECK': None})

        with patch.object(lexe.cli, 'Status') as status:
            result = runner.invoke(main, ['--config-fpath', str(config_fpath), 'status'])
            assert result.exit_code == 0
            defaults = status.call_args.args[0].opts
            assert defaults.ssh_ident_fpath is None
            assert not defaults.no_ssh_host_key_check

            result = runner.invoke(
                main,
                [
                    '--config-fpath',
                    str(config_fpath),
                    '--ssh-key',
                    str(relative_key_fpath),
                    '--no-ssh-host-key-check',
                    'status',
                ],
            )
            assert result.exit_code == 0
            opts = status.call_args.args[0].opts
            assert opts.ssh_ident_fpath.resolve() == key_fpath
            assert opts.ssh_ident_fpath.is_absolute()
            assert opts.no_ssh_host_key_check


class TestExec:
    def test_command(self, tmp_path):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text('project:\n  name: demo\n  vm-host: demo-vm\nservices:\n  web:\n')

        seen = {}

        class FakeExec:
            def __init__(self, config_opts, command, tty):
                seen['config_opts'] = config_opts
                seen['command'] = command
                seen['tty'] = tty

            def run(self):
                seen['ran'] = True

        with patch.object(lexe.cli, 'Exec', FakeExec):
            result = CliRunner().invoke(
                main,
                ['--config-fpath', str(config_fpath), 'exec', '--tty', 'bash', '-lc', 'echo hi'],
            )

        assert result.exit_code == 0
        assert seen['ran'] is True
        assert seen['config_opts'].config.project.name == 'demo'
        assert seen['config_opts'].config.project.vm_host == 'demo-vm'
        assert seen['config_opts'].config.project.path == tmp_path
        assert seen['command'] == ('bash', '-lc', 'echo hi')
        assert seen['tty'] is True
