from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
from subprocess import DEVNULL, CalledProcessError, CompletedProcess

import click
import yaml

from lexe.config import CLIOpts, ConfigOpts, HookCommand, LexeConfig
from lexe.environment import resolve_environment
from lexe.procs import docker_client_env, docker_host_url, sub_run


UNSET_COMPOSE_VAR = re.compile(
    r'^(?:time=.*? level=warning msg="|WARN\[\d+\]\s+)?'
    r'The \\?"([a-zA-Z_][a-zA-Z_0-9]*)\\?" variable is not set\. '
    r'Defaulting to a blank string\."?\s*$',
    re.MULTILINE,
)
REQUIRED_COMPOSE_VAR = re.compile(
    r'^error while interpolating [^:\n]+: required variable ([a-zA-Z_][a-zA-Z_0-9]*) '
    r'is missing a value(?::|$)',
    re.MULTILINE,
)


@dataclass
class Deploy:
    config_opts: ConfigOpts
    allow_dirty: bool = False
    restart_all: bool = False
    wait_timeout_seconds: int | None = None

    @property
    def config(self) -> LexeConfig:
        return self.config_opts.config

    @property
    def opts(self) -> CLIOpts:
        return self.config_opts.opts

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
    def compose_only(self) -> bool:
        return self.config.project.deploy_mode == 'compose'

    @property
    def strict_compose_environment(self) -> bool:
        return self.compose_only or bool(self.config.deploy.env_config)

    @property
    def wait_timeout(self) -> int:
        return self.wait_timeout_seconds or self.config.deploy.wait_timeout

    def run(self) -> None:
        self.ensure_required_files()
        manifest = self.compose_manifest() if self.compose_only else None

        click.echo(f'Loaded lexe config for {self.app_name} ({self.vm_host_name}).')
        with (
            docker_host_url(self.remote_host, self.opts) as docker_host,
            docker_client_env(self.remote_host, self.opts) as docker_env,
        ):
            if manifest is None:
                self.run_build_deploy(docker_host, docker_env)
            else:
                self.run_compose_deploy(manifest, self.compose_environment(docker_host, docker_env))

        click.echo('Deploy complete.')

    def compose_environment(self, docker_host: str, docker_env: dict[str, str]) -> dict[str, str]:
        deployment_env = resolve_environment(self.config)
        if self.strict_compose_environment:
            deployment_env.update(
                COMPOSE_DISABLE_ENV_FILE='1',
                COMPOSE_ENV_FILES='',
                COMPOSE_PROGRESS='plain',
                COMPOSE_ANSI='never',
            )
        if self.compose_only:
            deployment_env['COMPOSE_PROFILES'] = ''
        return (
            deployment_env
            | docker_env
            | {
                'COMPOSE_PROJECT_NAME': self.app_name,
                'DOCKER_HOST': docker_host,
                'DOCKER_CONTEXT': '',
            }
        )

    def run_build_deploy(self, docker_host: str, docker_env: dict[str, str]) -> None:
        dirty = self.is_dirty_worktree()
        self.ensure_dirty_allowed(dirty)
        contingent_service_names = self.contingent_service_names()
        exclusive_service_names = self.exclusive_service_names()
        deploy_service_names = self.deploy_service_names()
        pre_start_hooks = self.service_hooks('start_pre', deploy_service_names)
        image_ref = self.image_ref(dirty)
        compose_env = self.compose_environment(docker_host, docker_env) | {'LEXE_IMAGE': image_ref}
        services = self.validate_compose_model(
            compose_env,
            service_names=contingent_service_names + deploy_service_names,
        )
        click.echo(f'Deploying {image_ref} to {self.remote_host}.')

        click.echo('Building image locally...')
        sub_run('docker', 'build', '-t', image_ref, '.', cwd=self.app_dpath)

        click.echo('Transferring image to remote VM...')
        sub_run('docker', 'pussh', image_ref, self.remote_host, cwd=self.app_dpath, env=docker_env)

        if contingent_service_names:
            click.echo('Starting contingent services on remote VM...')
            recreate_arg = '--force-recreate' if self.restart_all else '--no-recreate'
            self.start_services(compose_env, recreate_arg, service_names=contingent_service_names)

        if exclusive_service_names and pre_start_hooks:
            click.echo('Stopping exclusive services on remote VM before pre-start hooks...')
            self.run_compose('stop', *exclusive_service_names, env=compose_env)

        self.run_hooks('pre-start', pre_start_hooks, compose_env, abort_on_failure=True)

        click.echo('Starting services on remote VM...')
        self.start_services(compose_env, '--force-recreate', service_names=deploy_service_names)

        self.run_hooks(
            'post-start',
            self.service_hooks('start_post', deploy_service_names),
            compose_env,
            abort_on_failure=False,
        )

        if contingent_service_names and not self.restart_all:
            self.warn_on_contingent_restart_policy_drift(
                {name: services[name] for name in contingent_service_names},
                docker_env | {'DOCKER_HOST': docker_host, 'DOCKER_CONTEXT': ''},
            )

        click.echo('Remote compose status:')
        status_args = ('ps',)
        if self.config.deploy.env_config:
            status_args += ('--format', 'table {{.Service}}\t{{.Status}}')
        result = self.run_compose(*status_args, capture=True, env=compose_env)
        if result.stdout:
            click.echo(result.stdout.rstrip())

    def run_compose_deploy(self, manifest: str, compose_env: dict[str, str]) -> None:
        click.echo(f'Deploying Compose project {self.app_name} to {self.remote_host}.')
        services = self.validate_compose_model(compose_env, manifest=manifest)
        if not services or any(
            not service.get('image') or 'build' in service for service in services.values()
        ):
            raise click.ClickException('Compose deployment requires an image for each service.')
        if any(
            mount['type'] == 'bind'
            and (not (source := mount.get('source')) or source.startswith('~'))
            for service in services.values()
            for mount in service.get('volumes', ())
        ):
            raise click.ClickException('Bind mounts need a VM path or a relative path without ~.')

        click.echo('Starting services on remote VM...')
        self.start_services(compose_env, '--no-build', manifest=manifest)

    def validate_compose_model(
        self,
        env: dict[str, str],
        *,
        manifest: str | None = None,
        service_names: tuple[str, ...] = (),
    ) -> dict:
        services = self.read_compose_model(
            env,
            manifest=manifest,
            service_names=service_names,
            resolve_paths=manifest is None,
        )['services']
        missing = sorted(
            name
            for name, service in services.items()
            if self.compose_restart_policy(service) is None
        )
        if missing:
            names = ', '.join(missing)
            raise click.ClickException(
                f'Missing restart policy for Compose services {names}. '
                'Set restart: unless-stopped for long-running services, restart: "no" '
                'to opt out, or set deploy.restart_policy.condition. '
                'A deploy.restart_policy block overrides restart and must specify condition.',
            )
        return services

    def read_compose_model(
        self,
        env: dict[str, str],
        *,
        manifest: str | None = None,
        service_names: tuple[str, ...] = (),
        resolve_paths: bool = True,
        literal_values: bool = False,
    ) -> dict:
        path_options = () if resolve_paths else ('--no-path-resolution',)
        result = self.run_compose(
            'config',
            *path_options,
            '--format',
            'json',
            *service_names,
            env=env,
            manifest=manifest,
        )
        try:
            # Compose escapes literal dollars when printing a re-importable model.
            stdout = result.stdout.replace('$$', '$') if literal_values else result.stdout
            model = json.loads(stdout)
        except json.JSONDecodeError:
            raise click.ClickException('Could not read the validated Compose model.') from None
        services = model.get('services') if isinstance(model, dict) else None
        if not isinstance(services, dict):
            raise click.ClickException('Could not read the validated Compose services.')
        if unselected := sorted(set(service_names) - services.keys()):
            names = ', '.join(unselected)
            raise click.ClickException(f'Compose did not resolve requested services: {names}.')
        if self.strict_compose_environment and any(
            value is None
            for service in services.values()
            for value in service.get('environment', {}).values()
        ):
            raise click.ClickException(
                'Compose has unset pass-through environment variables. '
                'Set them in env-config or provide defaults in the manifest.',
            )
        return model

    def compose_restart_policy(self, service: dict) -> tuple[str, int] | None:
        deployment_policy = (service.get('deploy') or {}).get('restart_policy')
        if deployment_policy is not None:
            # Compose passes this condition to Docker even if service-level restart is set.
            if not (condition := deployment_policy.get('condition')):
                return None
            retries = deployment_policy.get('max_attempts') or 0
        elif restart := service.get('restart'):
            condition, _, attempts = restart.partition(':')
            retries = int(attempts) if attempts.isdecimal() else 0
        else:
            return None
        return {'none': 'no', 'any': 'always'}.get(condition, condition), retries

    def warn_on_contingent_restart_policy_drift(
        self,
        services: dict[str, dict],
        docker_env: dict[str, str],
    ) -> None:
        try:
            listed = sub_run(
                'docker',
                'container',
                'ls',
                '--all',
                '--no-trunc',
                '--filter',
                f'label=com.docker.compose.project={self.app_name}',
                '--filter',
                'label=com.docker.compose.oneoff=False',
                '--format',
                '{{.ID}}\t{{.Label "com.docker.compose.service"}}',
                capture=True,
                env=docker_env,
            )
            containers = {
                container: name
                for container, _, name in (
                    row.partition('\t') for row in listed.stdout.splitlines()
                )
                if name in services
            }
            if not containers:
                return

            details = sub_run(
                'docker',
                'container',
                'inspect',
                '--format',
                '{{.Id}}\t{{.HostConfig.RestartPolicy.Name}}\t'
                '{{.HostConfig.RestartPolicy.MaximumRetryCount}}',
                *containers,
                capture=True,
                env=docker_env,
            )
            actual = {
                container: (policy or 'no', int(retries))
                for container, policy, retries in (
                    row.split('\t') for row in details.stdout.splitlines()
                )
            }
            changed = {
                name
                for container, name in containers.items()
                if actual[container] != self.compose_restart_policy(services[name])
            }
        except CalledProcessError, KeyError, ValueError:
            click.echo(
                'Warning: Could not verify restart policies on contingent containers.',
                err=True,
            )
            return

        if changed:
            names = ', '.join(sorted(changed))
            click.echo(
                f'Warning: Contingent services {names} retain a different restart policy. '
                'Run lexe deploy --restart-all to recreate them.',
                err=True,
            )

    def compose_manifest(self) -> str:
        if self.allow_dirty or self.restart_all:
            raise click.ClickException('--allow-dirty and --restart-all apply to build mode only.')
        manifest_fpath = self.app_dpath / 'compose.yaml'
        try:
            manifest = manifest_fpath.read_text(encoding='utf-8')
        except OSError, UnicodeError:
            raise click.ClickException(f'Could not read {manifest_fpath}.') from None
        self.validate_compose_source(manifest)
        return manifest

    def validate_compose_source(self, manifest: str) -> None:
        try:
            model = yaml.safe_load(manifest)
        except yaml.YAMLError:
            raise click.ClickException('Invalid compose.yaml.') from None
        if not isinstance(model, dict) or not isinstance(model.get('services'), dict):
            raise click.ClickException('compose.yaml must define a services mapping.')
        if 'include' in model:
            raise click.ClickException('Compose deployment does not support include.')
        file_error = 'Compose deployment requires a single self-contained file.'
        for service in model['services'].values():
            if not isinstance(service, dict):
                raise click.ClickException('compose.yaml contains an invalid service.')
            if 'build' in service:
                raise click.ClickException('Compose deployment requires registry images.')
            if {'env_file', 'label_file'} & service.keys() or any(
                isinstance(service.get(key), dict) and 'file' in service[key]
                for key in ('extends', 'credential_spec')
            ):
                raise click.ClickException(file_error)
        for key in ('configs', 'secrets'):
            entries = model.get(key)
            if isinstance(entries, dict) and any(
                isinstance(value, dict) and 'file' in value for value in entries.values()
            ):
                raise click.ClickException(file_error)

    def run_compose(
        self,
        *args: str,
        env: dict[str, str],
        manifest: str | None = None,
        capture: bool = False,
        check: bool = True,
    ) -> CompletedProcess[str]:
        command = ('docker', *self.compose_args(), *args)
        private_output = self.strict_compose_environment or args[0] == 'config'
        stdin = {'input': manifest, 'encoding': 'utf-8'} if manifest is not None else {}
        if private_output and manifest is None:
            stdin['stdin'] = DEVNULL
        try:
            result = sub_run(
                *command,
                cwd=self.app_dpath,
                env=env,
                capture=capture or private_output,
                check=check and not private_output,
                **stdin,
            )
        except CalledProcessError:
            if not private_output:
                raise
            raise click.ClickException(f'Could not run Compose {args[0]}.') from None
        if args[0] == 'config' and (self.strict_compose_environment or result.returncode):
            stderr = result.stderr or ''
            variables = set(REQUIRED_COMPOSE_VAR.findall(stderr))
            if self.strict_compose_environment:
                variables.update(UNSET_COMPOSE_VAR.findall(stderr))
            if variables:
                names = ', '.join(sorted(variables))
                raise click.ClickException(f'Missing Compose variables: {names}.')
        if result.returncode and check:
            message = f'Compose {args[0]} failed (exit {result.returncode}).'
            if args[0] != 'config':
                message += ' Run lexe status to see service state.'
            elif not self.strict_compose_environment:
                message += (
                    ' From the project directory, set LEXE_IMAGE to your image tag and run '
                    'docker compose -f compose.yaml -f compose.server.yaml config --quiet.'
                )
            raise click.ClickException(message)
        return result

    @property
    def remote_host(self) -> str:
        return f'{self.vm_host_name}.exe.xyz'

    def ensure_required_files(self) -> None:
        required = ('compose.yaml',)
        if not self.compose_only:
            required += ('Dockerfile', 'compose.server.yaml')
        for name in required:
            if not (self.app_dpath / name).exists():
                raise click.ClickException(f'Missing required deploy file: {name}')

    def is_dirty_worktree(self) -> bool:
        result = sub_run('git', 'status', '--short', capture=True, cwd=self.app_dpath)
        return bool(result.stdout.strip())

    def ensure_dirty_allowed(self, dirty: bool) -> None:
        if dirty and not self.allow_dirty:
            raise click.ClickException(
                'Git working tree is dirty. Re-run with --allow-dirty to deploy '
                'uncommitted changes.',
            )

    def image_ref(self, dirty: bool) -> str:
        commit_sha = sub_run(
            'git',
            'rev-parse',
            'HEAD',
            capture=True,
            cwd=self.app_dpath,
        ).stdout.strip()
        release_tag = f'v{date.today().isoformat()}-{commit_sha[:7]}'
        if dirty:
            release_tag += '-dirty'
        return f'{self.app_name}:{release_tag}'

    @property
    def compose_project_directory(self) -> str:
        if self.compose_only:
            return f'/srv/lexe/{self.app_name}'
        return str(self.app_dpath.absolute())

    def compose_args(self) -> tuple[str, ...]:
        if self.compose_only:
            return ('compose', '--project-directory', self.compose_project_directory, '-f', '-')
        return ('compose', '-f', 'compose.yaml', '-f', 'compose.server.yaml')

    def deploy_service_names(self) -> tuple[str, ...]:
        service_names = tuple(
            service_name
            for service_name, service in self.config.services.items()
            if service.deploy in ('always', 'exclusive')
        )
        if service_names:
            return service_names

        raise click.ClickException(
            'No services are configured for direct deploy. Mark at least one service with '
            'deploy: always or deploy: exclusive.',
        )

    def contingent_service_names(self) -> tuple[str, ...]:
        return tuple(
            service_name
            for service_name, service in self.config.services.items()
            if service.deploy == 'contingent'
        )

    def exclusive_service_names(self) -> tuple[str, ...]:
        return tuple(
            service_name
            for service_name, service in self.config.services.items()
            if service.deploy == 'exclusive'
        )

    def start_services(
        self,
        compose_env: dict[str, str],
        *options: str,
        service_names: tuple[str, ...] = (),
        manifest: str | None = None,
    ) -> None:
        self.run_compose(
            'up',
            '-d',
            '--wait',
            '--wait-timeout',
            str(self.wait_timeout),
            *options,
            '--remove-orphans',
            *service_names,
            env=compose_env,
            manifest=manifest,
        )

    def service_hooks(
        self,
        attr_name: str,
        service_names: tuple[str, ...],
    ) -> list[tuple[str, HookCommand]]:
        return [
            (service_name, hook_command)
            for service_name in service_names
            for hook_command in getattr(self.config.services[service_name].hooks, attr_name)
        ]

    def run_hooks(
        self,
        phase: str,
        hooks: list[tuple[str, HookCommand]],
        compose_env: dict[str, str],
        *,
        abort_on_failure: bool,
    ) -> None:
        for index, (service_name, hook_command) in enumerate(hooks, start=1):
            click.echo(
                f'Running {phase} hook {index} on service '
                f'{service_name}: {self.display_command(hook_command)}',
            )
            result = self.run_compose(
                'run',
                '--rm',
                '--env',
                f'LEXE_HOOK_NAME={phase}',
                *self.compose_run_args(service_name, hook_command),
                env=compose_env,
                capture=True,
                check=abort_on_failure,
            )
            if result.returncode != 0:
                click.echo(
                    f'{phase.capitalize()} hook {index} failed on service '
                    f'{service_name} with exit code {result.returncode}.',
                )
                if not self.config.deploy.env_config:
                    self.echo_hook_output(result.stdout, label='stdout')
                    self.echo_hook_output(result.stderr, label='stderr')

    def compose_run_args(self, service_name: str, hook_command: HookCommand) -> tuple[str, ...]:
        if isinstance(hook_command, str):
            return ('--entrypoint', 'sh', service_name, '-lc', hook_command)

        assert hook_command
        return ('--entrypoint', hook_command[0], service_name, *hook_command[1:])

    def display_command(self, hook_command: HookCommand) -> str:
        if isinstance(hook_command, str):
            return hook_command

        return ' '.join(hook_command)

    def echo_hook_output(self, text: str, *, label: str) -> None:
        stripped = text.strip()
        if stripped:
            click.echo(f'Hook {label}: {stripped}')
