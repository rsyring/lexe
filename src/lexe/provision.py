from dataclasses import dataclass, field
import json
from subprocess import CompletedProcess
import time

import click

from lexe.config import CLIOpts, ConfigOpts, LexeConfig
from lexe.procs import ssh


CONTAINERD_SNAPSHOTTER_STATUS = 'io.containerd.snapshotter.v1'

APT_UPDATE_CONFIG = '/etc/apt/apt.conf.d/zz-lexe-automatic-updates'
APT_UPDATE_TIMERS = ('apt-daily.timer', 'apt-daily-upgrade.timer')
APT_UPDATE_OPTIONS = {
    'APT::Periodic::Enable': '1',
    'APT::Periodic::Update-Package-Lists': '1',
    'APT::Periodic::Unattended-Upgrade': '1',
    'Unattended-Upgrade::OnlyOnACPower': 'false',
    'Unattended-Upgrade::Automatic-Reboot': 'true',
    'Unattended-Upgrade::Automatic-Reboot-WithUsers': 'true',
    'Unattended-Upgrade::Automatic-Reboot-Time': '03:30',
}
APT_UPDATE_ORIGINS = (
    '${distro_id}:${distro_codename}',
    '${distro_id}:${distro_codename}-security',
    '${distro_id}:${distro_codename}-updates',
    '${distro_id}ESMApps:${distro_codename}-apps-security',
    '${distro_id}ESM:${distro_codename}-infra-security',
)

WRITE_APT_UPDATE_CONFIG = r"""
config=$1
contents=$(cat)
if printf '%s\n' "$contents" | cmp -s "$config" -; then
    exit 0
fi
pending=$(mktemp "${config%/*}/.${config##*/}.XXXXXX")
trap 'rm -f -- "$pending"' EXIT
printf '%s\n' "$contents" > "$pending"
chmod 644 "$pending"
mv -T -- "$pending" "$config"
"""


@dataclass(frozen=True)
class ExeDevVm:
    vm_name: str
    status: str


@dataclass
class ExeDev:
    opts: CLIOpts = field(default_factory=CLIOpts)
    wait_timeout_seconds: int = 120
    wait_interval_seconds: int = 2

    def host_ssh_failure_message(self, vm_name: str, command: tuple[str, ...], result) -> str:
        message = [
            f'Command failed on {vm_name!r} with exit code {result.returncode}: '
            + ' '.join(command),
        ]
        if stdout := (result.stdout or '').strip():
            message.append(f'STDOUT: {stdout}')
        if stderr := (result.stderr or '').strip():
            message.append(f'STDERR: {stderr}')
        return '\n'.join(message)

    def list_vms(self) -> dict[str, ExeDevVm]:
        result = ssh('exe.dev', 'ls', '--json', capture=True, opts=self.opts)
        payload = json.loads(result.stdout)
        return {
            vm['vm_name']: ExeDevVm(vm_name=vm['vm_name'], status=vm['status'])
            for vm in payload['vms']
        }

    def ensure_vm(self, vm_name: str) -> bool:
        if vm_name in self.list_vms():
            return False

        self.create_vm(vm_name)
        return True

    def create_vm(self, vm_name: str) -> None:
        result = ssh('exe.dev', 'new', '--name', vm_name, '--json', capture=True, opts=self.opts)
        confirmation_error = f'exe.dev did not confirm creation of {vm_name!r}.'
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise click.ClickException(confirmation_error) from exc

        if not isinstance(payload, dict):
            raise click.ClickException(confirmation_error)
        if error := payload.get('error'):
            raise click.ClickException(f'Could not create {vm_name!r}: {error}')
        if payload.get('vm_name') != vm_name:
            raise click.ClickException(confirmation_error)

    def vm_ssh_dest(self, vm_name: str) -> str:
        return f'{vm_name}.exe.xyz'

    def host_ssh(self, vm_name: str, *args, **kwargs):
        return ssh(self.vm_ssh_dest(vm_name), *args, opts=self.opts, **kwargs)

    def checked_host_ssh(
        self,
        vm_name: str,
        *command: str,
        action: str | None = None,
        **kwargs,
    ) -> CompletedProcess[str]:
        result = self.host_ssh(vm_name, *command, capture=True, check=False, **kwargs)
        if result.returncode:
            description = (action,) if action else command
            raise click.ClickException(self.host_ssh_failure_message(vm_name, description, result))
        return result

    def wait_for_ssh(self, vm_name: str) -> None:
        deadline = time.monotonic() + self.wait_timeout_seconds

        while time.monotonic() < deadline:
            result = self.host_ssh(vm_name, 'true', capture=True, check=False)
            if result.returncode == 0:
                return

            attempt_output = '\n'.join(
                text
                for text in ((result.stderr or '').strip(), (result.stdout or '').strip())
                if text
            )
            click.echo(f'SSH attempt output: {attempt_output}')
            time.sleep(self.wait_interval_seconds)

        raise click.ClickException(f'Timed out waiting for SSH reachability on {vm_name!r}.')

    def ensure_automatic_updates(self, vm_name: str) -> None:
        self.ensure_unattended_upgrades_package(vm_name)

        # APT appends list values across files unless the existing lists are cleared.
        config = '\n'.join(
            (
                *(f'{key} "{value}";' for key, value in APT_UPDATE_OPTIONS.items()),
                '#clear Unattended-Upgrade::Allowed-Origins;',
                '#clear Unattended-Upgrade::Origins-Pattern;',
                'Unattended-Upgrade::Allowed-Origins {',
                *(f'    "{origin}";' for origin in APT_UPDATE_ORIGINS),
                '};',
                '',
            ),
        )
        self.checked_host_ssh(
            vm_name,
            'sudo',
            '-n',
            'sh',
            '-ec',
            WRITE_APT_UPDATE_CONFIG,
            'sh',
            APT_UPDATE_CONFIG,
            action=f'write APT policy at {APT_UPDATE_CONFIG}',
            input=config,
        )
        self.verify_apt_update_policy(vm_name)

        if self.apt_update_timers_ready(vm_name):
            return

        systemctl = ('sudo', '-n', 'systemctl')
        self.checked_host_ssh(vm_name, *systemctl, 'unmask', *APT_UPDATE_TIMERS)
        self.checked_host_ssh(vm_name, *systemctl, 'enable', '--now', *APT_UPDATE_TIMERS)
        if not self.apt_update_timers_ready(vm_name):
            timers = ', '.join(APT_UPDATE_TIMERS)
            raise click.ClickException(
                f'APT timers on {vm_name!r} are not enabled and active: {timers}.',
            )

    def ensure_unattended_upgrades_package(self, vm_name: str) -> None:
        query = ('dpkg-query', '-W', '-f=${db:Status-Status}', 'unattended-upgrades')
        result = self.host_ssh(vm_name, *query, capture=True, check=False)
        if result.returncode == 0 and result.stdout.strip() == 'installed':
            return
        if result.returncode not in (0, 1):
            raise click.ClickException(self.host_ssh_failure_message(vm_name, query, result))

        update = (
            'sudo',
            '-n',
            'env',
            'LC_ALL=C',
            'apt-get',
            '-o',
            'APT::Update::Error-Mode=any',
            'update',
        )
        deadline = time.monotonic() + self.wait_timeout_seconds
        while True:
            result = self.host_ssh(vm_name, *update, capture=True, check=False)
            if result.returncode == 0:
                break
            if 'Could not get lock' not in result.stderr or time.monotonic() >= deadline:
                raise click.ClickException(self.host_ssh_failure_message(vm_name, update, result))
            time.sleep(self.wait_interval_seconds)

        self.checked_host_ssh(
            vm_name,
            'sudo',
            '-n',
            'env',
            'DEBIAN_FRONTEND=noninteractive',
            'apt-get',
            '-o',
            f'DPkg::Lock::Timeout={self.wait_timeout_seconds}',
            'install',
            '-y',
            '--no-install-recommends',
            'unattended-upgrades',
        )

    def verify_apt_update_policy(self, vm_name: str) -> None:
        result = self.checked_host_ssh(
            vm_name,
            'sudo',
            '-n',
            'apt-config',
            'dump',
            '--format',
            '%f=%v%n',
            'APT::Periodic',
            'Unattended-Upgrade',
        )
        entries = [line.partition('=') for line in result.stdout.splitlines()]
        effective = {key.lower(): value for key, separator, value in entries if separator}
        mismatches = [
            f'{key} must be {value!r}'
            for key, value in APT_UPDATE_OPTIONS.items()
            if effective.get(key.lower()) != value
        ]
        allowed = 'unattended-upgrade::allowed-origins'
        patterns = 'unattended-upgrade::origins-pattern'
        origins = {value for key, _, value in entries if key.lower().startswith(f'{allowed}::')}
        if origins != set(APT_UPDATE_ORIGINS) or any(
            value
            for key, value in effective.items()
            if key == patterns or key.startswith(f'{patterns}::')
        ):
            mismatches.append('unattended upgrades must allow only the configured Ubuntu origins')
        if mismatches:
            details = '\n'.join(mismatches)
            raise click.ClickException(f'Unexpected APT update policy on {vm_name!r}.\n{details}')

    def apt_update_timers_ready(self, vm_name: str) -> bool:
        result = self.checked_host_ssh(
            vm_name,
            'systemctl',
            'show',
            '--property=ActiveState,UnitFileState',
            *APT_UPDATE_TIMERS,
        )
        states = result.stdout.strip().split('\n\n')
        expected = {'ActiveState=active', 'UnitFileState=enabled'}
        return len(states) == len(APT_UPDATE_TIMERS) and all(
            set(state.splitlines()) == expected for state in states
        )

    def ensure_docker(self, vm_name: str) -> None:
        deadline = time.monotonic() + self.wait_timeout_seconds

        while time.monotonic() < deadline:
            result = self.host_ssh(
                vm_name,
                'docker',
                'info',
                '--format',
                '{{.ServerVersion}}',
                capture=True,
                check=False,
            )
            if result.returncode == 0:
                return
            time.sleep(self.wait_interval_seconds)

        raise click.ClickException(f'Timed out waiting for Docker availability on {vm_name!r}.')

    def ensure_docker_at_boot(self, vm_name: str) -> None:
        state = self.checked_host_ssh(
            vm_name,
            'systemctl',
            'show',
            '--property=UnitFileState',
            '--value',
            'docker.service',
        )
        if state.stdout.strip() != 'enabled':
            self.checked_host_ssh(vm_name, 'sudo', '-n', 'systemctl', 'enable', 'docker.service')

    def docker_driver_status(self, vm_name: str, *, check: bool):
        return self.host_ssh(
            vm_name,
            'docker',
            'info',
            '--format',
            '{{.DriverStatus}}',
            capture=True,
            check=check,
        )

    def containerd_image_store_enabled(self, vm_name: str) -> bool:
        result = self.docker_driver_status(vm_name, check=False)
        return result.returncode == 0 and CONTAINERD_SNAPSHOTTER_STATUS in result.stdout

    def daemon_config(self, vm_name: str) -> dict:
        command = ('sudo', 'cat', '/etc/docker/daemon.json')
        result = self.host_ssh(vm_name, *command, capture=True, check=False)
        if result.returncode == 0:
            return json.loads(result.stdout)
        if 'No such file or directory' in result.stderr:
            return {}
        raise click.ClickException(self.host_ssh_failure_message(vm_name, command, result))

    def desired_daemon_config(self, current_config: dict) -> dict:
        features = current_config.get('features') or {}
        return current_config | {
            'features': features | {'containerd-snapshotter': True},
        }

    def containerd_image_store_daemon_config(self, current_config: dict) -> str:
        return (
            json.dumps(
                self.desired_daemon_config(current_config),
                indent=2,
                sort_keys=True,
            )
            + '\n'
        )

    def ensure_containerd_image_store(self, vm_name: str) -> bool:
        if self.containerd_image_store_enabled(vm_name):
            return False

        current_config = self.daemon_config(vm_name)
        desired_config = self.desired_daemon_config(current_config)
        if current_config == desired_config:
            return False

        self.host_ssh(vm_name, 'sudo', 'mkdir', '-p', '/etc/docker')
        self.host_ssh(
            vm_name,
            'sudo',
            'tee',
            '/etc/docker/daemon.json',
            capture=True,
            input=self.containerd_image_store_daemon_config(current_config),
        )
        self.host_ssh(vm_name, 'sudo', 'systemctl', 'restart', 'docker', capture=True)
        return True

    def verify_containerd_image_store(self, vm_name: str) -> None:
        command = ('docker', 'info', '--format', '{{.DriverStatus}}')
        result = self.host_ssh(vm_name, *command, capture=True, check=False)
        if result.returncode != 0:
            raise click.ClickException(self.host_ssh_failure_message(vm_name, command, result))
        if CONTAINERD_SNAPSHOTTER_STATUS not in result.stdout:
            driver_status = result.stdout.strip() or '<empty>'
            raise click.ClickException(
                f'Docker on {vm_name!r} is not using the containerd image store.\n'
                f'DriverStatus: {driver_status}',
            )

    def make_public(self, vm_name: str) -> None:
        ssh('exe.dev', 'share', 'set-public', vm_name, capture=True, opts=self.opts)

    def set_proxy_port(self, vm_name: str, port: int) -> None:
        ssh('exe.dev', 'share', 'port', vm_name, str(port), capture=True, opts=self.opts)

    def destroy_vm(self, vm_name: str) -> bool:
        if vm_name not in self.list_vms():
            return False

        ssh('exe.dev', 'rm', vm_name, capture=True, opts=self.opts)
        return True


@dataclass
class Provision:
    config_opts: ConfigOpts
    exe_dev: ExeDev | None = None

    def __post_init__(self) -> None:
        if self.exe_dev is None:
            self.exe_dev = ExeDev(opts=self.config_opts.opts)

    @property
    def config(self) -> LexeConfig:
        return self.config_opts.config

    @property
    def app_name(self) -> str:
        return self.config.project.name

    @property
    def vm_host_name(self) -> str:
        return self.config.project.vm_host

    def run(self) -> None:
        click.echo(f'Loaded lexe config for {self.app_name} ({self.vm_host_name}).')

        created = self.exe_dev.ensure_vm(self.vm_host_name)
        if created:
            click.echo(f'Created exe.dev VM: {self.vm_host_name}')
        else:
            click.echo(f'Using existing exe.dev VM: {self.vm_host_name}')

        click.echo('Waiting for SSH reachability...')
        self.exe_dev.wait_for_ssh(self.vm_host_name)

        if self.config.project.deploy_mode == 'compose':
            self.exe_dev.ensure_docker(self.vm_host_name)
        else:
            self.prepare_build_vm()

        self.exe_dev.ensure_docker_at_boot(self.vm_host_name)
        click.echo('Ensuring automatic host updates...')
        self.exe_dev.ensure_automatic_updates(self.vm_host_name)

        if self.config.public:
            if self.config.project.deploy_mode == 'compose' and self.config.public.port:
                self.exe_dev.set_proxy_port(self.vm_host_name, self.config.public.port)
            click.echo('Enabling public HTTP proxy.')
            self.exe_dev.make_public(self.vm_host_name)

        click.echo('Provision complete.')

    def prepare_build_vm(self) -> None:
        click.echo('Ensuring Docker uses the containerd image store...')
        changed = self.exe_dev.ensure_containerd_image_store(self.vm_host_name)
        if changed:
            click.echo('Enabled Docker containerd image store.')
        else:
            click.echo('Docker containerd image store already enabled.')

        click.echo('Verifying Docker availability...')
        self.exe_dev.ensure_docker(self.vm_host_name)

        click.echo('Verifying Docker containerd image store...')
        self.exe_dev.verify_containerd_image_store(self.vm_host_name)


@dataclass
class Destroy:
    config_opts: ConfigOpts
    exe_dev: ExeDev | None = None

    def __post_init__(self) -> None:
        if self.exe_dev is None:
            self.exe_dev = ExeDev(opts=self.config_opts.opts)

    @property
    def config(self) -> LexeConfig:
        return self.config_opts.config

    @property
    def app_name(self) -> str:
        return self.config.project.name

    @property
    def vm_host_name(self) -> str:
        return self.config.project.vm_host

    def run(self) -> None:
        click.echo(f'Loaded lexe config for {self.app_name} ({self.vm_host_name}).')

        destroyed = self.exe_dev.destroy_vm(self.vm_host_name)
        if destroyed:
            click.echo(f'Destroyed exe.dev VM: {self.vm_host_name}')
        else:
            click.echo(f'No exe.dev VM found: {self.vm_host_name}')

        click.echo('Destroy complete.')
