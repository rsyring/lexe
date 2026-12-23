from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

import click

from lexe.config import ConfigOpts, LexeConfig
from lexe.procs import CalledProcessError, docker_client_env, docker_host_url, sub_run
from lexe.provision import ExeDev


@dataclass
class Status:
    config_opts: ConfigOpts
    exe_dev: ExeDev | None = None
    healthcheck_timeout_seconds: float = 3.0

    def __post_init__(self) -> None:
        if self.exe_dev is None:
            self.exe_dev = ExeDev(opts=self.config_opts.opts)

    @property
    def config(self) -> LexeConfig:
        return self.config_opts.config

    @property
    def app_dpath(self) -> Path:
        return self.config.project.path

    @property
    def app_name(self) -> str:
        return self.config.project.name

    @property
    def vm_host_name(self) -> str:
        return self.config.project.vm_host

    @property
    def remote_host(self) -> str:
        return self.exe_dev.vm_ssh_dest(self.vm_host_name)

    @property
    def healthcheck_url(self) -> str | None:
        if not self.config.public:
            return None

        return self.config.public.healthcheck_url

    def run(self) -> None:
        click.echo(f'App: {self.app_name}')
        click.echo(f'VM host: {self.vm_host_name}')

        vm_reachable = self.is_vm_reachable()
        click.echo(f'VM reachable: {self.yes_no(vm_reachable)}')

        if vm_reachable:
            running, compose_status = self.container_status()
        else:
            running, compose_status = 'unknown (VM unreachable)', None
        click.echo(f'Compose project running: {running}')
        if compose_status:
            click.echo('Compose status details:')
            click.echo(compose_status)

        latest_log_entry = self.latest_log_entry()
        if latest_log_entry:
            click.echo(f'Latest log entry: {latest_log_entry}')
        else:
            click.echo('Latest log entry: none')

        if self.healthcheck_url:
            click.echo(self.healthcheck_summary())
        else:
            click.echo('Healthcheck: not configured')

    def is_vm_reachable(self) -> bool:
        result = self.exe_dev.host_ssh(
            self.vm_host_name,
            'true',
            capture=True,
            check=False,
        )
        if result.returncode and result.stderr:
            click.echo(result.stderr.rstrip(), err=True)
        return result.returncode == 0

    def container_status(self) -> tuple[str, str | None]:
        failure = 'unknown (Docker status query failed)', None
        opts = self.config_opts.opts
        remote_host = self.remote_host
        try:
            with (
                docker_host_url(remote_host, opts) as docker_host,
                docker_client_env(remote_host, opts) as docker_env,
            ):
                result = sub_run(
                    'docker',
                    'container',
                    'ls',
                    '--all',
                    '--filter',
                    f'label=com.docker.compose.project={self.app_name}',
                    '--filter',
                    'label=com.docker.compose.oneoff=False',
                    '--format',
                    '{{.State}}\t{{.Label "com.docker.compose.service"}}\t{{.Status}}',
                    capture=True,
                    check=False,
                    env=docker_env | {'DOCKER_HOST': docker_host, 'DOCKER_CONTEXT': ''},
                )
        except CalledProcessError, OSError:
            return failure
        if result.returncode != 0:
            if result.stderr:
                click.echo(result.stderr.rstrip(), err=True)
            return failure
        rows = result.stdout.splitlines()
        running = any(row.partition('\t')[0] == 'running' for row in rows)
        return self.yes_no(running), '\n'.join(rows) or None

    def latest_log_entry(self) -> str | None:
        logs_fpath = self.app_dpath / 'lexe-logs.md'
        if not logs_fpath.exists():
            return None

        lines = [line.strip() for line in logs_fpath.read_text().splitlines() if line.strip()]
        if not lines:
            return None
        return lines[-1]

    def healthcheck_summary(self) -> str:
        assert self.healthcheck_url

        try:
            response = urlopen(self.healthcheck_url, timeout=self.healthcheck_timeout_seconds)
            status_code = response.getcode()
            if 200 <= status_code < 300:
                return f'Healthcheck: healthy ({status_code}) {self.healthcheck_url}'
            return f'Healthcheck: unhealthy ({status_code}) {self.healthcheck_url}'
        except HTTPError as exc:
            return f'Healthcheck: unhealthy ({exc.code}) {self.healthcheck_url}'
        except URLError as exc:
            return f'Healthcheck: error ({exc.reason}) {self.healthcheck_url}'

    def yes_no(self, value: bool) -> str:
        return 'yes' if value else 'no'
