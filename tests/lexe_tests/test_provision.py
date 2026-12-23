from dataclasses import dataclass, field
import json
from pathlib import Path
from stat import S_IMODE
from subprocess import CompletedProcess
from unittest.mock import patch

import click
import pytest

from lexe.config import CLIOpts, ConfigOpts, LexeConfig
from lexe.procs import sub_run
from lexe.provision import WRITE_APT_UPDATE_CONFIG, Destroy, ExeDev, Provision


def make_config_opts(*, path: Path = Path('/repo/app'), public: bool = False) -> ConfigOpts:
    config = LexeConfig.model_validate(
        {
            'project': {'path': path, 'name': 'demo', 'vm-host': 'demo-vm'},
            'services': {'web': {}},
            **({'public': {'port': 8000}} if public else {}),
        },
    )
    return ConfigOpts(config=config, opts=CLIOpts())


@dataclass
class FakeExeDev:
    ensure_vm_result: bool = False
    ensure_containerd_image_store_result: bool = False
    destroy_vm_result: bool = False
    calls: list[tuple[str, str]] = field(default_factory=list)

    def ensure_vm(self, vm_name: str) -> bool:
        self.calls.append(('ensure_vm', vm_name))
        return self.ensure_vm_result

    def wait_for_ssh(self, vm_name: str) -> None:
        self.calls.append(('wait_for_ssh', vm_name))

    def ensure_automatic_updates(self, vm_name: str) -> None:
        self.calls.append(('ensure_automatic_updates', vm_name))

    def ensure_docker(self, vm_name: str) -> None:
        self.calls.append(('ensure_docker', vm_name))

    def ensure_docker_at_boot(self, vm_name: str) -> None:
        self.calls.append(('ensure_docker_at_boot', vm_name))

    def ensure_containerd_image_store(self, vm_name: str) -> bool:
        self.calls.append(('ensure_containerd_image_store', vm_name))
        return self.ensure_containerd_image_store_result

    def verify_containerd_image_store(self, vm_name: str) -> None:
        self.calls.append(('verify_containerd_image_store', vm_name))

    def make_public(self, vm_name: str) -> None:
        self.calls.append(('make_public', vm_name))

    def set_proxy_port(self, vm_name: str, port: int) -> None:
        self.calls.append((f'proxy:{port}', vm_name))

    def destroy_vm(self, vm_name: str) -> bool:
        self.calls.append(('destroy_vm', vm_name))
        return self.destroy_vm_result


class TestProvision:
    @pytest.mark.parametrize('created', [True, False])
    def test_compose_prepares_vm_before_sharing(self, created):
        exe_dev = FakeExeDev(ensure_vm_result=created)
        config = LexeConfig.model_validate(
            {
                'project': {
                    'path': Path('/repo/app'),
                    'name': 'demo',
                    'vm-host': 'demo-vm',
                    'deploy-mode': 'compose',
                },
                'public': {'port': 9000},
            },
        )

        Provision(ConfigOpts(config, CLIOpts()), exe_dev=exe_dev).run()

        assert exe_dev.calls == [
            ('ensure_vm', 'demo-vm'),
            ('wait_for_ssh', 'demo-vm'),
            ('ensure_docker', 'demo-vm'),
            ('ensure_docker_at_boot', 'demo-vm'),
            ('ensure_automatic_updates', 'demo-vm'),
            ('proxy:9000', 'demo-vm'),
            ('make_public', 'demo-vm'),
        ]

    def test_run(self, capsys):
        exe_dev = FakeExeDev(ensure_vm_result=True, ensure_containerd_image_store_result=True)

        provision = Provision(config_opts=make_config_opts(public=True), exe_dev=exe_dev)

        provision.run()

        assert exe_dev.calls == [
            ('ensure_vm', 'demo-vm'),
            ('wait_for_ssh', 'demo-vm'),
            ('ensure_containerd_image_store', 'demo-vm'),
            ('ensure_docker', 'demo-vm'),
            ('verify_containerd_image_store', 'demo-vm'),
            ('ensure_docker_at_boot', 'demo-vm'),
            ('ensure_automatic_updates', 'demo-vm'),
            ('make_public', 'demo-vm'),
        ]
        assert capsys.readouterr().out == (
            'Loaded lexe config for demo (demo-vm).\n'
            'Created exe.dev VM: demo-vm\n'
            'Waiting for SSH reachability...\n'
            'Ensuring Docker uses the containerd image store...\n'
            'Enabled Docker containerd image store.\n'
            'Verifying Docker availability...\n'
            'Verifying Docker containerd image store...\n'
            'Ensuring automatic host updates...\n'
            'Enabling public HTTP proxy.\n'
            'Provision complete.\n'
        )

    def test_run_when_containerd_image_store_already_enabled(self, capsys):
        exe_dev = FakeExeDev(ensure_vm_result=False, ensure_containerd_image_store_result=False)

        Provision(config_opts=make_config_opts(), exe_dev=exe_dev).run()

        assert exe_dev.calls == [
            ('ensure_vm', 'demo-vm'),
            ('wait_for_ssh', 'demo-vm'),
            ('ensure_containerd_image_store', 'demo-vm'),
            ('ensure_docker', 'demo-vm'),
            ('verify_containerd_image_store', 'demo-vm'),
            ('ensure_docker_at_boot', 'demo-vm'),
            ('ensure_automatic_updates', 'demo-vm'),
        ]
        assert capsys.readouterr().out == (
            'Loaded lexe config for demo (demo-vm).\n'
            'Using existing exe.dev VM: demo-vm\n'
            'Waiting for SSH reachability...\n'
            'Ensuring Docker uses the containerd image store...\n'
            'Docker containerd image store already enabled.\n'
            'Verifying Docker availability...\n'
            'Verifying Docker containerd image store...\n'
            'Ensuring automatic host updates...\n'
            'Provision complete.\n'
        )

    def test_update_failure_stops_before_public_sharing(self, capsys):
        exe_dev = FakeExeDev()
        failure = click.ClickException('APT failed')
        with (
            patch.object(exe_dev, 'ensure_automatic_updates', side_effect=failure),
            pytest.raises(click.ClickException, match='APT failed'),
        ):
            Provision(config_opts=make_config_opts(public=True), exe_dev=exe_dev).run()

        assert ('make_public', 'demo-vm') not in exe_dev.calls
        assert 'Provision complete.' not in capsys.readouterr().out


class TestAutomaticUpdates:
    @pytest.fixture
    def policy(self):
        return (
            'APT::Periodic::Enable=1\n'
            'APT::Periodic::Update-Package-Lists=1\n'
            'APT::Periodic::Unattended-Upgrade=1\n'
            'Unattended-Upgrade::OnlyOnACPower=false\n'
            'Unattended-Upgrade::Automatic-Reboot=true\n'
            'Unattended-Upgrade::Automatic-Reboot-WithUsers=true\n'
            'Unattended-Upgrade::Automatic-Reboot-Time=03:30\n'
            'Unattended-Upgrade::Allowed-Origins=\n'
            'Unattended-Upgrade::Allowed-Origins::=${distro_id}:${distro_codename}\n'
            'Unattended-Upgrade::Allowed-Origins::=${distro_id}:${distro_codename}-security\n'
            'Unattended-Upgrade::Allowed-Origins::=${distro_id}:${distro_codename}-updates\n'
            'Unattended-Upgrade::Allowed-Origins::=${distro_id}ESMApps:${distro_codename}-apps-security\n'
            'Unattended-Upgrade::Allowed-Origins::=${distro_id}ESM:${distro_codename}-infra-security\n'
        )

    @pytest.mark.parametrize('timer_state', ['enabled', 'masked', 'disabled'])
    def test_reconciles_timer_state(self, policy, timer_state):
        current_state = timer_state
        timer_changes = []

        def fake_ssh(host, *command, **kwargs):
            nonlocal current_state
            assert host == 'demo-vm.exe.xyz'
            if command[0] == 'dpkg-query':
                return CompletedProcess(command, 0, stdout='installed')
            if command[:4] == ('sudo', '-n', 'sh', '-ec'):
                config = kwargs['input']
                assert '#clear Unattended-Upgrade::Allowed-Origins;' in config
                assert '#clear Unattended-Upgrade::Origins-Pattern;' in config
                assert 'APT::Periodic::Enable "1";' in config
                assert 'Unattended-Upgrade::Automatic-Reboot-WithUsers "true";' in config
                for setting in policy.splitlines():
                    if setting.startswith('Unattended-Upgrade::Allowed-Origins::='):
                        origin = setting.partition('=')[2]
                        assert f'    "{origin}";' in config
                return CompletedProcess(command, 0)
            if command[:4] == ('sudo', '-n', 'apt-config', 'dump'):
                return CompletedProcess(command, 0, stdout=policy)
            if command[:2] == ('systemctl', 'show'):
                active = 'active' if current_state == 'enabled' else 'inactive'
                states = (
                    'ActiveState=active\nUnitFileState=enabled\n\n'
                    f'ActiveState={active}\nUnitFileState={current_state}\n'
                )
                return CompletedProcess(command, 0, stdout=states)
            if command[:4] == ('sudo', '-n', 'systemctl', 'unmask'):
                timer_changes.append('unmask')
                return CompletedProcess(command, 0)
            if command[:5] == ('sudo', '-n', 'systemctl', 'enable', '--now'):
                current_state = 'enabled'
                timer_changes.append('enable')
                return CompletedProcess(command, 0)
            pytest.fail(f'Unexpected remote command: {command}')

        with patch('lexe.provision.ssh', autospec=True, side_effect=fake_ssh):
            exe_dev = ExeDev()
            exe_dev.ensure_automatic_updates('demo-vm')
            exe_dev.ensure_automatic_updates('demo-vm')

        assert current_state == 'enabled'
        assert timer_changes == ([] if timer_state == 'enabled' else ['unmask', 'enable'])

    def test_reports_timer_that_stays_inactive(self, policy):
        inactive = (
            'ActiveState=active\nUnitFileState=enabled\n\n'
            'ActiveState=inactive\nUnitFileState=enabled\n'
        )
        results = [
            CompletedProcess((), 0, stdout='installed'),
            CompletedProcess((), 0),
            CompletedProcess((), 0, stdout=policy),
            CompletedProcess((), 0, stdout=inactive),
            CompletedProcess((), 0),
            CompletedProcess((), 0),
            CompletedProcess((), 0, stdout=inactive),
        ]
        with (
            patch('lexe.provision.ssh', autospec=True, side_effect=results),
            pytest.raises(click.ClickException, match="APT timers on 'demo-vm'"),
        ):
            ExeDev().ensure_automatic_updates('demo-vm')

    def test_reports_failed_policy_write(self):
        results = [
            CompletedProcess((), 0, stdout='installed'),
            CompletedProcess((), 1, stderr='Permission denied'),
        ]
        with (
            patch('lexe.provision.ssh', autospec=True, side_effect=results),
            pytest.raises(click.ClickException, match='write APT policy at') as failure,
        ):
            ExeDev().ensure_automatic_updates('demo-vm')

        assert 'Permission denied' in str(failure.value)
        assert WRITE_APT_UPDATE_CONFIG not in str(failure.value)

    def test_writes_policy_only_when_content_changes(self, tmp_path):
        config_fpath = tmp_path / 'zz-lexe-automatic-updates'
        config = 'APT::Periodic::Enable "1";\n'
        command = ('sh', '-ec', WRITE_APT_UPDATE_CONFIG, 'sh', config_fpath)

        sub_run(*command, input=config)
        assert config_fpath.read_text() == config
        installed = config_fpath.stat()
        assert S_IMODE(installed.st_mode) == 0o644

        sub_run(*command, input=config)
        assert config_fpath.stat().st_ino == installed.st_ino

        config_fpath.write_text('APT::Periodic::Enable "0";\n')
        sub_run(*command, input=config)
        assert config_fpath.read_text() == config
        assert config_fpath.stat().st_ino != installed.st_ino
        assert list(tmp_path.iterdir()) == [config_fpath]

    @pytest.mark.parametrize(
        ('overrides', 'message'),
        [
            ('APT::Periodic::Enable=0\n', 'APT::Periodic::Enable must be'),
            (
                'Unattended-Upgrade::Automatic-Reboot-WithUsers=false\n',
                'Automatic-Reboot-WithUsers',
            ),
            (
                'Unattended-Upgrade::Origins-Pattern::=origin=other\n',
                'only the configured Ubuntu origins',
            ),
        ],
    )
    def test_rejects_overridden_policy(self, policy, overrides, message):
        results = [
            CompletedProcess((), 0, stdout='installed'),
            CompletedProcess((), 0),
            CompletedProcess((), 0, stdout=policy + overrides),
        ]
        with (
            patch('lexe.provision.ssh', autospec=True, side_effect=results),
            pytest.raises(click.ClickException, match=message),
        ):
            ExeDev().ensure_automatic_updates('demo-vm')

    def test_installs_package_after_apt_lock_clears(self):
        results = [
            CompletedProcess((), 1, stdout=''),
            CompletedProcess((), 100, stderr='Could not get lock /var/lib/apt/lists/lock'),
            CompletedProcess((), 0),
            CompletedProcess((), 0),
        ]
        with patch('lexe.provision.ssh', autospec=True, side_effect=results) as ssh:
            ExeDev(wait_interval_seconds=0).ensure_unattended_upgrades_package('demo-vm')

        query, first_update, retry, install = (call.args for call in ssh.call_args_list)
        assert query[1] == 'dpkg-query'
        assert first_update == retry
        assert retry[-1] == 'update'
        assert 'DPkg::Lock::Timeout=120' in install
        assert install[-4:] == ('install', '-y', '--no-install-recommends', 'unattended-upgrades')


class TestDestroy:
    def test_run(self, capsys):
        exe_dev = FakeExeDev(destroy_vm_result=True)

        Destroy(config_opts=make_config_opts(), exe_dev=exe_dev).run()

        assert exe_dev.calls == [('destroy_vm', 'demo-vm')]
        assert capsys.readouterr().out == (
            'Loaded lexe config for demo (demo-vm).\n'
            'Destroyed exe.dev VM: demo-vm\n'
            'Destroy complete.\n'
        )

    def test_run_when_vm_missing(self, capsys):
        exe_dev = FakeExeDev(destroy_vm_result=False)

        Destroy(config_opts=make_config_opts(), exe_dev=exe_dev).run()

        assert exe_dev.calls == [('destroy_vm', 'demo-vm')]
        assert capsys.readouterr().out == (
            'Loaded lexe config for demo (demo-vm).\n'
            'No exe.dev VM found: demo-vm\n'
            'Destroy complete.\n'
        )


class TestExeDev:
    @pytest.mark.parametrize('state', ['enabled', 'disabled'])
    def test_docker_starts_at_boot(self, state):
        results = [CompletedProcess((), 0, stdout=f'{state}\n'), CompletedProcess((), 0)]
        with patch('lexe.provision.ssh', autospec=True, side_effect=results) as ssh:
            ExeDev().ensure_docker_at_boot('demo-vm')

        commands = [call.args[1:] for call in ssh.call_args_list]
        assert commands[0] == (
            'systemctl',
            'show',
            '--property=UnitFileState',
            '--value',
            'docker.service',
        )
        assert commands[1:] == (
            [('sudo', '-n', 'systemctl', 'enable', 'docker.service')] if state == 'disabled' else []
        )

    def test_ensure_vm_creates_missing_vm(self, monkeypatch):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('exe.dev', 'ls', '--json'):
                return CompletedProcess(args, 0, stdout='{"vms": []}', stderr='')
            return CompletedProcess(args, 0, stdout='{"vm_name": "demo-vm"}', stderr='')

        monkeypatch.setattr('lexe.provision.ssh', fake_ssh)

        assert ExeDev().ensure_vm('demo-vm') is True
        assert calls == [
            ((('exe.dev', 'ls', '--json')), {'capture': True, 'opts': CLIOpts()}),
            (
                (('exe.dev', 'new', '--name', 'demo-vm', '--json')),
                {'capture': True, 'opts': CLIOpts()},
            ),
        ]

    @pytest.mark.parametrize(
        ('response', 'message'),
        [
            ('{"error": "name already exists"}', 'name already exists'),
            ('{"vm_name": "another-vm"}', 'did not confirm creation'),
            ('unexpected output', 'did not confirm creation'),
        ],
    )
    def test_create_vm_requires_confirmation(self, response, message):
        with (
            patch(
                'lexe.provision.ssh',
                return_value=CompletedProcess(('ssh',), 0, stdout=response, stderr=''),
            ),
            pytest.raises(click.ClickException, match=message),
        ):
            ExeDev().create_vm('demo-vm')

    def test_wait_for_ssh_retries_until_success(self, capsys):
        results = [
            CompletedProcess(('ssh',), 255, stdout='', stderr='not ready'),
            CompletedProcess(('ssh',), 0, stdout='', stderr=''),
        ]
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            return results.pop(0)

        with (
            patch('lexe.provision.ssh', side_effect=fake_ssh),
            patch('lexe.provision.time.sleep', int),
        ):
            ExeDev(wait_timeout_seconds=1, wait_interval_seconds=0).wait_for_ssh('demo-vm')

        assert len(calls) == 2
        assert all(call[0] == ('demo-vm.exe.xyz', 'true') for call in calls)
        assert all(
            call[1] == {'capture': True, 'check': False, 'opts': CLIOpts()} for call in calls
        )
        assert capsys.readouterr().out == 'SSH attempt output: not ready\n'

    def test_ensure_docker_retries_until_success(self, monkeypatch):
        results = [
            CompletedProcess(('ssh',), 1, stdout='', stderr='docker restarting'),
            CompletedProcess(('ssh',), 0, stdout='28.2.2', stderr=''),
        ]
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            return results.pop(0)

        monkeypatch.setattr('lexe.provision.ssh', fake_ssh)
        monkeypatch.setattr('lexe.provision.time.sleep', int)

        ExeDev(wait_timeout_seconds=1, wait_interval_seconds=0).ensure_docker('demo-vm')

        assert len(calls) == 2
        assert all(
            call[0] == ('demo-vm.exe.xyz', 'docker', 'info', '--format', '{{.ServerVersion}}')
            for call in calls
        )
        assert all(
            call[1] == {'capture': True, 'check': False, 'opts': CLIOpts()} for call in calls
        )

    def test_ensure_containerd_image_store_restarts_docker_when_changed(self):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            if args[-4:] == ('docker', 'info', '--format', '{{.DriverStatus}}'):
                return CompletedProcess(args, 0, stdout='[]', stderr='')
            if args[-3:] == ('sudo', 'cat', '/etc/docker/daemon.json'):
                return CompletedProcess(
                    args,
                    1,
                    stdout='',
                    stderr='cat: /etc/docker/daemon.json: No such file or directory',
                )
            return CompletedProcess(args, 0, stdout='', stderr='')

        with patch('lexe.provision.ssh', side_effect=fake_ssh):
            assert ExeDev().ensure_containerd_image_store('demo-vm')

        assert calls[0] == (
            (
                'demo-vm.exe.xyz',
                'docker',
                'info',
                '--format',
                '{{.DriverStatus}}',
            ),
            {'capture': True, 'check': False, 'opts': CLIOpts()},
        )
        assert calls[1] == (
            (
                'demo-vm.exe.xyz',
                'sudo',
                'cat',
                '/etc/docker/daemon.json',
            ),
            {'capture': True, 'check': False, 'opts': CLIOpts()},
        )
        assert calls[2] == (
            (
                'demo-vm.exe.xyz',
                'sudo',
                'mkdir',
                '-p',
                '/etc/docker',
            ),
            {'opts': CLIOpts()},
        )
        assert calls[3] == (
            (
                'demo-vm.exe.xyz',
                'sudo',
                'tee',
                '/etc/docker/daemon.json',
            ),
            {
                'capture': True,
                'input': '{\n  "features": {\n    "containerd-snapshotter": true\n  }\n}\n',
                'opts': CLIOpts(),
            },
        )
        assert calls[4] == (
            (
                'demo-vm.exe.xyz',
                'sudo',
                'systemctl',
                'restart',
                'docker',
            ),
            {'capture': True, 'opts': CLIOpts()},
        )

    def test_ensure_containerd_image_store_merges_existing_daemon_config(self):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            if args[-4:] == ('docker', 'info', '--format', '{{.DriverStatus}}'):
                return CompletedProcess(args, 0, stdout='[]', stderr='')
            if args[-3:] == ('sudo', 'cat', '/etc/docker/daemon.json'):
                return CompletedProcess(
                    args,
                    0,
                    stdout='{"debug": true, "features": {"other": false}}',
                    stderr='',
                )
            return CompletedProcess(args, 0, stdout='', stderr='')

        with patch('lexe.provision.ssh', side_effect=fake_ssh):
            assert ExeDev().ensure_containerd_image_store('demo-vm')

        assert calls[3] == (
            (
                'demo-vm.exe.xyz',
                'sudo',
                'tee',
                '/etc/docker/daemon.json',
            ),
            {
                'capture': True,
                'input': json.dumps(
                    {
                        'debug': True,
                        'features': {
                            'containerd-snapshotter': True,
                            'other': False,
                        },
                    },
                    indent=2,
                    sort_keys=True,
                )
                + '\n',
                'opts': CLIOpts(),
            },
        )

    def test_ensure_containerd_image_store_is_noop_when_unchanged(self):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            if args[-4:] == ('docker', 'info', '--format', '{{.DriverStatus}}'):
                return CompletedProcess(args, 0, stdout='[]', stderr='')
            return CompletedProcess(
                args,
                0,
                stdout='{"features": {"containerd-snapshotter": true}}',
                stderr='',
            )

        with patch('lexe.provision.ssh', side_effect=fake_ssh):
            assert ExeDev().ensure_containerd_image_store('demo-vm') is False

        assert calls == [
            (
                (
                    'demo-vm.exe.xyz',
                    'docker',
                    'info',
                    '--format',
                    '{{.DriverStatus}}',
                ),
                {'capture': True, 'check': False, 'opts': CLIOpts()},
            ),
            (
                (
                    'demo-vm.exe.xyz',
                    'sudo',
                    'cat',
                    '/etc/docker/daemon.json',
                ),
                {'capture': True, 'check': False, 'opts': CLIOpts()},
            ),
        ]

    def test_ensure_containerd_image_store_skips_config_when_runtime_is_ready(self):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            return CompletedProcess(
                args,
                0,
                stdout='[["driver-type","io.containerd.snapshotter.v1"]]',
                stderr='',
            )

        with patch('lexe.provision.ssh', side_effect=fake_ssh):
            assert ExeDev().ensure_containerd_image_store('demo-vm') is False

        assert calls == [
            (
                (
                    'demo-vm.exe.xyz',
                    'docker',
                    'info',
                    '--format',
                    '{{.DriverStatus}}',
                ),
                {'capture': True, 'check': False, 'opts': CLIOpts()},
            ),
        ]

    def test_daemon_config_reports_empty_failures(self):
        with (
            patch(
                'lexe.provision.ssh',
                return_value=CompletedProcess(
                    ('ssh',),
                    1,
                    stdout='',
                    stderr='',
                ),
            ),
            pytest.raises(click.ClickException) as exc_info,
        ):
            ExeDev().daemon_config('demo-vm')

        message = str(exc_info.value)
        assert 'exit code 1' in message
        assert 'sudo cat /etc/docker/daemon.json' in message

    def test_verify_containerd_image_store(self, monkeypatch):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            return CompletedProcess(
                args,
                0,
                stdout='[["driver-type","io.containerd.snapshotter.v1"]]',
                stderr='',
            )

        monkeypatch.setattr('lexe.provision.ssh', fake_ssh)

        ExeDev().verify_containerd_image_store('demo-vm')
        assert calls == [
            (
                (
                    'demo-vm.exe.xyz',
                    'docker',
                    'info',
                    '--format',
                    '{{.DriverStatus}}',
                ),
                {'capture': True, 'check': False, 'opts': CLIOpts()},
            ),
        ]

    def test_destroy_vm_removes_existing_vm(self, monkeypatch):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('exe.dev', 'ls', '--json'):
                return CompletedProcess(
                    args,
                    0,
                    stdout='{"vms": [{"vm_name": "demo-vm", "status": "running"}]}',
                    stderr='',
                )
            return CompletedProcess(args, 0, stdout='', stderr='')

        monkeypatch.setattr('lexe.provision.ssh', fake_ssh)

        assert ExeDev().destroy_vm('demo-vm') is True
        assert calls == [
            ((('exe.dev', 'ls', '--json')), {'capture': True, 'opts': CLIOpts()}),
            ((('exe.dev', 'rm', 'demo-vm')), {'capture': True, 'opts': CLIOpts()}),
        ]

    def test_destroy_vm_is_noop_when_missing(self, monkeypatch):
        calls = []

        def fake_ssh(*args, **kwargs):
            calls.append((args, kwargs))
            return CompletedProcess(args, 0, stdout='{"vms": []}', stderr='')

        monkeypatch.setattr('lexe.provision.ssh', fake_ssh)

        assert ExeDev().destroy_vm('demo-vm') is False
        assert calls == [((('exe.dev', 'ls', '--json')), {'capture': True, 'opts': CLIOpts()})]
