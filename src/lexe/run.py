from dataclasses import KW_ONLY, dataclass
import json
from posixpath import join as join_path
from posixpath import normpath
import re
from signal import SIGINT, signal
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4

import click

from lexe.config import ConfigOpts
from lexe.deploy import Deploy
from lexe.procs import CalledProcessError, docker_client_env, docker_host_url, sub_run


DOCKER_PROXY_ENV = {'ALL_PROXY', 'FTP_PROXY', 'HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY'}


def _environment(entries: list[str] | None) -> dict[str, str]:
    return dict(entry.split('=', 1) for entry in entries or () if '=' in entry)


def _escape_compose_values(value: object) -> object:
    # The launch model has already been interpolated by `compose config`.
    if isinstance(value, str):
        return value.replace('$', '$$')
    if isinstance(value, dict):
        return {key: _escape_compose_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_escape_compose_values(item) for item in value]
    return value


@dataclass
class Run:
    config_opts: ConfigOpts
    command: tuple[str, ...]
    _: KW_ONLY
    service: str | None = None
    entrypoint: str | None = None
    no_tty: bool = False

    @property
    def service_name(self) -> str:
        if self.service is not None:
            return self.service
        return self.config_opts.config.run.service or 'web'

    @property
    def app_name(self) -> str:
        return self.config_opts.config.project.name

    def error(self, message: str) -> click.ClickException:
        return click.ClickException(f'{self.app_name}/{self.service_name}: {message}')

    def run(self) -> int:
        deployment = Deploy(self.config_opts)
        manifest = deployment.compose_manifest() if deployment.compose_only else None
        opts = self.config_opts.opts
        try:
            with (
                docker_host_url(deployment.remote_host, opts) as docker_host,
                docker_client_env(deployment.remote_host, opts) as docker_env,
            ):
                engine_env = docker_env | {'DOCKER_HOST': docker_host, 'DOCKER_CONTEXT': ''}
                return self.run_on_vm(deployment, manifest, engine_env)
        except OSError:
            raise self.error('Could not prepare the one-off command.') from None

    def run_on_vm(
        self,
        deployment: Deploy,
        manifest: str | None,
        engine_env: dict[str, str],
    ) -> int:
        containers = self.deployed_containers(engine_env)
        replicas = containers.get(self.service_name)
        if not replicas:
            choices = ', '.join(sorted(containers)) or 'none'
            raise self.error(f'Service is not deployed. Deployed services: {choices}.')

        image_ids = {replica['Image'] for replica in replicas}
        if len(image_ids) != 1:
            raise self.error(
                'Service containers use different images. Reconcile the deployment first.',
            )
        (image_id,) = image_ids
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id):
            raise self.error('Could not determine the deployed image ID.')
        (image,) = self.inspect('image', (image_id,), engine_env, 'inspect the deployed image')

        compose_env = deployment.compose_environment(engine_env['DOCKER_HOST'], engine_env)
        if not deployment.compose_only:
            compose_env['LEXE_IMAGE'] = self.build_image_ref(containers, replicas)
        try:
            model = deployment.read_compose_model(
                compose_env,
                manifest=manifest,
                service_names=(self.service_name,),
                literal_values=True,
            )
        except click.ClickException as exc:
            raise self.error(exc.format_message()) from None

        service = model.get('services', {}).get(self.service_name)
        if service is None:
            raise self.error('Service is missing from the Compose model. Check the deploy inputs.')
        launch_model = self.launch_model(model, service, replicas, image_id, image, engine_env)
        return self.launch(
            launch_model,
            compose_env,
            project_directory=deployment.compose_project_directory,
        )

    def deployed_containers(self, env: dict[str, str]) -> dict[str, list[dict]]:
        try:
            result = sub_run(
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
                '{{.ID}}',
                env=env,
                capture=True,
            )
        except CalledProcessError:
            raise self.error('Could not list deployed containers. Check SSH and Docker.') from None

        ids = tuple(result.stdout.splitlines())
        if not ids:
            return {}
        containers = {}
        for container in self.inspect('container', ids, env, 'inspect deployed containers'):
            service = container['Config']['Labels'].get('com.docker.compose.service')
            if service:
                containers.setdefault(service, []).append(container)
        return containers

    def inspect(
        self,
        kind: str,
        refs: tuple[str, ...],
        env: dict[str, str],
        operation: str,
    ) -> list[dict]:
        try:
            result = sub_run('docker', kind, 'inspect', *refs, env=env, capture=True)
            return json.loads(result.stdout)
        except CalledProcessError, json.JSONDecodeError:
            raise self.error(f'Could not {operation} on the VM. Check lexe status.') from None

    def build_image_ref(self, containers: dict[str, list[dict]], replicas: list[dict]) -> str:
        release = re.compile(rf'{re.escape(self.app_name)}:v\d{{4}}-\d\d-\d\d-[0-9a-f]+(?:-dirty)?')
        direct = [
            replica
            for name, config in self.config_opts.config.services.items()
            if config.deploy != 'contingent'
            for replica in containers.get(name, ())
        ]
        for group in (replicas, direct):
            refs = {replica['Config']['Image'] for replica in group}
            refs = {ref for ref in refs if release.fullmatch(ref)}
            if len(refs) > 1:
                raise self.error('The deployed build image is ambiguous. Reconcile the deployment.')
            if refs:
                return refs.pop()
        return ''

    def launch_model(
        self,
        model: dict,
        service: dict,
        replicas: list[dict],
        image_id: str,
        image: dict,
        engine_env: dict[str, str],
    ) -> dict:
        service_env = self.service_environment(service, image, replicas)

        network_mode = service.get('network_mode') or ''
        if (
            network_mode == 'host'
            or network_mode.startswith(('service:', 'container:'))
            or any(
                service.get(k)
                for k in ('links', 'volumes_from', 'models', 'provider', 'use_api_socket')
            )
            or any(
                (service.get(k) or '').startswith(('service:', 'container:'))
                for k in ('ipc', 'pid')
            )
        ):
            raise self.error('Service requires networking or namespaces unavailable to a one-off.')

        drop = {
            'build',
            'command',
            'container_name',
            'depends_on',
            'deploy',
            'domainname',
            'env_file',
            'hostname',
            'label_file',
            'labels',
            'mac_address',
            'ports',
            'post_start',
            'pre_start',
            'pre_stop',
            'profiles',
            'restart',
            'scale',
        }
        task = {key: value for key, value in service.items() if key not in drop}
        task.update(
            image=image_id,
            environment=service_env,
            pull_policy='never',
            healthcheck={'disable': True},
        )
        if resources := (service.get('deploy') or {}).get('resources'):
            task['deploy'] = {'resources': resources}
        if self.entrypoint is not None:
            task['entrypoint'] = [self.entrypoint] if self.entrypoint else []

        networks = self.existing_networks(model, task, replicas)
        volumes = self.existing_volumes(model, task, replicas, engine_env)
        launch = {'services': {self.service_name: task}, 'networks': networks, 'volumes': volumes}
        for kind in ('configs', 'secrets'):
            refs = task.get(kind, ())
            if refs:
                launch[kind] = {ref['source']: model[kind][ref['source']] for ref in refs}
        return launch

    def service_environment(
        self,
        service: dict,
        image: dict,
        replicas: list[dict],
    ) -> dict[str, str | None]:
        # Docker adds client proxy defaults outside the Compose model. Reuse the deployed
        # values for proxies that the service model doesn't set explicitly.
        deployed_envs = [_environment(replica['Config'].get('Env')) for replica in replicas]
        proxy_env = {
            key: value for key, value in deployed_envs[0].items() if key.upper() in DOCKER_PROXY_ENV
        }
        service_env = proxy_env | (service.get('environment') or {})
        merged_env = _environment(image['Config'].get('Env')) | service_env
        expected = {key: value for key, value in merged_env.items() if value is not None}
        if any(expected != deployed for deployed in deployed_envs):
            raise self.error('Service environment differs from deployment. Check deploy inputs.')
        return service_env

    def existing_networks(self, model: dict, task: dict, replicas: list[dict]) -> dict:
        if mode := task.get('network_mode'):
            if any(replica['HostConfig']['NetworkMode'] != mode for replica in replicas):
                raise self.error('Service network mode differs from deployment.')
            return {}

        networks = {
            key: {'name': model['networks'][key]['name'], 'external': True}
            for key in task.get('networks', ())
        }
        names = {network['name'] for network in networks.values()}
        if any(names != set(replica['NetworkSettings']['Networks']) for replica in replicas):
            raise self.error('Service networks differ from the deployed container attachments.')
        if networks:
            identity = {'aliases', 'ipv4_address', 'ipv6_address', 'link_local_ips', 'mac_address'}
            task['networks'] = {
                key: {
                    name: value for name, value in (settings or {}).items() if name not in identity
                }
                for key, settings in task['networks'].items()
            }
        return networks

    def existing_volumes(
        self,
        model: dict,
        task: dict,
        replicas: list[dict],
        engine_env: dict[str, str],
    ) -> dict:
        volumes = {}
        mounts = []
        shared_mounts = {}
        for mount in task.get('volumes', ()):
            source = mount.get('source')
            kind = mount['type']
            target = normpath(mount['target'])
            subpath = ''
            if kind == 'volume' and source:
                volumes[source] = {'name': model['volumes'][source]['name'], 'external': True}
                source = volumes[source]['name']
                subpath = (mount.get('volume') or {}).get('subpath') or ''
            elif kind == 'bind':
                mount = mount | {'bind': (mount.get('bind') or {}) | {'create_host_path': False}}
                source = normpath(source)
            elif kind not in ('volume', 'tmpfs'):
                raise self.error(f'Service uses an unsupported mount type ({kind}).')
            mounts.append(mount)
            if source and kind in ('bind', 'volume'):
                shared_mounts[target] = (kind, source, not mount.get('read_only', False), subpath)
        for kind, parent in (('configs', '/'), ('secrets', '/run/secrets')):
            for ref in task.get(kind, ()):
                key = ref['source']
                if source := model[kind][key].get('file'):
                    target = normpath(join_path(parent, ref.get('target') or key))
                    shared_mounts.setdefault(target, ('bind', normpath(source), False, ''))

        other_volumes = set()
        for replica in replicas:
            actual = {}
            volume_options = {
                normpath(mount['Target']): mount
                for mount in (replica.get('HostConfig', {}).get('Mounts') or ())
                if mount['Type'] == 'volume'
            }
            for mount in replica.get('Mounts', ()):
                target = normpath(mount['Destination'])
                if mount['Type'] == 'bind':
                    actual[target] = ('bind', normpath(mount['Source']), mount['RW'], '')
                elif mount['Type'] == 'volume':
                    options = volume_options.get(target)
                    if target in shared_mounts:
                        subpath = ((options or {}).get('VolumeOptions') or {}).get('Subpath') or ''
                        actual[target] = ('volume', mount['Name'], mount['RW'], subpath)
                    elif options is None or options.get('Source'):
                        other_volumes.add(mount['Name'])
            if actual != shared_mounts:
                raise self.error('Service mounts differ from deployment. Check Compose files.')

        if other_volumes:
            extras = self.inspect(
                'volume',
                tuple(sorted(other_volumes)),
                engine_env,
                'inspect volumes',
            )
            if any(
                'com.docker.volume.anonymous' not in (volume.get('Labels') or {})
                for volume in extras
            ):
                raise self.error('A deployed named volume is missing from the Compose service.')
        if mounts:
            task['volumes'] = mounts
        return volumes

    def launch(self, model: dict, env: dict[str, str], *, project_directory: str) -> int:
        name = f'{self.app_name}-{self.service_name}-run-{uuid4().hex[:12]}'
        tty_args = () if not self.no_tty and sys.stdin.isatty() and sys.stdout.isatty() else ('-T',)
        task_env = model['services'][self.service_name].pop('environment', None) or {}
        model = _escape_compose_values(model)
        launch_env = env | {
            'COMPOSE_IGNORE_ORPHANS': 'true',
            'COMPOSE_REMOVE_ORPHANS': 'false',
        }
        # Give Compose the service environment without writing its values to the task file.
        variables = {
            key: f'LEXE_RUN_ENV_{index}'
            for index, (key, value) in enumerate(task_env.items())
            if value is not None
        }
        launch_env.update({variable: task_env[key] for key, variable in variables.items()})
        model['services'][self.service_name]['environment'] = {
            key: f'${{{variables[key]}}}' if key in variables else None for key in task_env
        }
        with NamedTemporaryFile(
            mode='w',
            prefix='lexe-run-',
            suffix='.json',
            encoding='utf-8',
            delete_on_close=False,
        ) as manifest:
            json.dump(model, manifest)
            manifest.close()
            click.echo(f'Running {self.app_name}/{self.service_name} as {name}.', err=True)
            # In the foreground Docker receives the same terminal interrupt and forwards it.
            previous = signal(SIGINT, lambda *_: None)
            try:
                result = sub_run(
                    'docker',
                    'compose',
                    '-p',
                    self.app_name,
                    '--project-directory',
                    project_directory,
                    '-f',
                    manifest.name,
                    'run',
                    '--rm',
                    '--no-deps',
                    '--pull',
                    'never',
                    '--name',
                    name,
                    *tty_args,
                    '--',
                    self.service_name,
                    *self.command,
                    cwd=self.config_opts.config.project.path,
                    env=launch_env,
                    check=False,
                    log_command=False,
                )
            except CalledProcessError:
                raise self.error(f'Could not launch {name}. Check SSH and Docker.') from None
            finally:
                signal(SIGINT, previous)
        return 128 - result.returncode if result.returncode < 0 else result.returncode
