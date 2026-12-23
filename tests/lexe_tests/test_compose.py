from contextlib import nullcontext
import json
from os import environ
from pathlib import Path
from shutil import which
from subprocess import CompletedProcess
from unittest.mock import patch

import click
from pydantic import ValidationError
import pytest

from lexe.config import CLIOpts, ConfigOpts, DeploymentConfig, LexeConfig
from lexe.deploy import Deploy
from lexe.environment import resolve_environment
from lexe.procs import sub_run
from lexe.provision import ExeDev
from lexe.status import Status


EXAMPLES_DPATH = Path(__file__).resolve().parents[2] / 'examples'


class TestComposeConfig:
    def test_load_without_build_services(self):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'compose')
        assert config.project.deploy_mode == 'compose'
        assert not config.services
        assert config.deploy.env_config == ('compose-defaults', 'compose-deploy')

    def test_rejects_build_service_settings(self):
        with pytest.raises(ValidationError, match=r'Compose mode takes its services and hooks'):
            LexeConfig.model_validate(
                {
                    'project': {
                        'path': EXAMPLES_DPATH,
                        'name': 'demo',
                        'vm-host': 'demo-vm',
                        'deploy-mode': 'compose',
                    },
                    'services': {'web': {}},
                },
            )

    @pytest.fixture
    def compose_data(self):
        return {
            'project': {
                'path': EXAMPLES_DPATH,
                'name': 'demo',
                'vm-host': 'demo-vm',
                'deploy-mode': 'compose',
            },
        }

    def test_accepts_healthcheck_url(self, compose_data):
        url = 'https://demo.invalid/health'
        config = LexeConfig.model_validate(compose_data | {'public': {'healthcheck-url': url}})
        assert config.public is not None
        assert config.public.healthcheck_url == url

    @pytest.mark.parametrize(
        ('key', 'value', 'message'),
        [
            ('name', '../example', 'Compose project name'),
            ('vm-host', 'user@elsewhere', 'valid exe.dev VM name'),
            ('deploy-mode', 'compose-only', 'deploy-mode'),
        ],
    )
    def test_rejects_invalid_project_settings(self, compose_data, key, value, message):
        compose_data['project'][key] = value
        with pytest.raises(ValidationError, match=message):
            LexeConfig.model_validate(compose_data)

    @pytest.mark.parametrize(
        ('extra', 'invalid_key'),
        [
            ({'public': {'healthcheck_url': 'https://demo.invalid'}}, 'public.healthcheck_url'),
            ({'public': {'prot': 9000}}, 'public.prot'),
            ({'deploys': {'env-config': 'other'}}, 'deploys'),
        ],
    )
    def test_rejects_unknown_compose_keys(self, compose_data, extra, invalid_key):
        with pytest.raises(ValidationError) as failure:
            LexeConfig.model_validate(compose_data | extra)
        assert f'Unknown Compose configuration keys: {invalid_key}' in str(failure.value)

    def test_rejects_unknown_project_keys(self, compose_data):
        compose_data['project']['typo'] = True
        with pytest.raises(ValidationError, match=r'project\.typo'):
            LexeConfig.model_validate(compose_data)


class TestDeploymentEnvironment:
    def test_resolves_in_selected_order(self):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'compose')
        assert resolve_environment(config) == {
            'APP_TEST_VALUE': 'compose-example-value',
            'APP_TEST_FLAG': 'true',
        }

    @pytest.mark.parametrize('name', ['PATH', 'DOCKER_HOST', 'invalid=key'])
    def test_rejects_invalid_environment_names(self, name):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'compose')
        with (
            patch('lexe.environment.EnvConfig.select_in_order', return_value={name: 'value'}),
            pytest.raises(click.ClickException, match='invalid or reserved variable name'),
        ):
            resolve_environment(config)

    def test_unknown_selection_aborts_before_ssh(self):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'compose').model_copy(
            update={'deploy': DeploymentConfig.model_validate({'env-config': 'unknown-profile'})},
        )
        with (
            patch('lexe.deploy.sub_run') as command,
            pytest.raises(click.ClickException, match='unknown-profile'),
        ):
            Deploy(ConfigOpts(config, CLIOpts())).run()
        command.assert_not_called()

    def test_build_secrets_reach_compose_but_not_image_commands(self):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'flask')

        def run(*args, **kwargs):
            stdout = '954c1db' if args[:2] == ('git', 'rev-parse') else ''
            values = kwargs.get('env', {})
            if args[:2] == ('docker', 'compose'):
                assert values['APP_TEST_VALUE'] == 'flask-example-value'
                assert values['COMPOSE_DISABLE_ENV_FILE'] == '1'
                if args[-5:] == ('config', '--format', 'json', 'redis', 'web'):
                    stdout = json.dumps(
                        {
                            'services': {
                                'web': {'image': 'flask:example', 'restart': 'unless-stopped'},
                                'redis': {'image': 'redis:alpine', 'restart': 'unless-stopped'},
                            },
                        },
                    )
            else:
                assert 'APP_TEST_VALUE' not in values
            return CompletedProcess(args, 0, stdout=stdout, stderr='')

        with patch('lexe.deploy.sub_run', side_effect=run) as command:
            Deploy(ConfigOpts(config, CLIOpts()), allow_dirty=True).run()
        calls = [call.args for call in command.call_args_list]
        assert any('up' in args for args in calls)
        assert any('run' in args for args in calls)

    def test_build_stops_before_image_build_on_missing_compose_value(self):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'flask')

        def run(*args, **kwargs):
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='954c1db')
            assert args[-5:] == ('config', '--format', 'json', 'redis', 'web')
            warning = (
                r'time="today" level=warning msg="The \"DB_PASSWORD\" variable is not set. '
                r'Defaulting to a blank string."'
            )
            return CompletedProcess(args, 0, stderr=warning)

        with (
            patch('lexe.deploy.sub_run', side_effect=run),
            pytest.raises(click.ClickException, match='Missing Compose variables: DB_PASSWORD'),
        ):
            Deploy(ConfigOpts(config, CLIOpts())).run()


class TestComposeDeploy:
    @pytest.fixture
    def deploy(self):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / 'compose')
        return Deploy(ConfigOpts(config, CLIOpts()))

    def test_runs_validation_and_startup_with_same_local_inputs(self, deploy):
        with (
            patch('lexe.deploy.sub_run') as docker,
            patch(
                'lexe.deploy.docker_client_env',
                return_value=nullcontext({'PATH': '/tmp/test-bin'}),
            ) as docker_env,
        ):
            docker.return_value = CompletedProcess(
                ('docker',),
                0,
                stdout='{"services":{"web":{"image":"nginx:alpine","restart":"unless-stopped"}}}',
            )
            deploy.run()

        docker_env.assert_called_once_with('lexe-compose-example.exe.xyz', deploy.opts)
        validation, startup = docker.call_args_list
        prefix = (
            'docker',
            'compose',
            '--project-directory',
            '/srv/lexe/compose-example',
            '-f',
            '-',
        )
        assert validation.args == (*prefix, 'config', '--no-path-resolution', '--format', 'json')
        assert startup.args == (
            *prefix,
            'up',
            '-d',
            '--wait',
            '--wait-timeout',
            '90',
            '--no-build',
            '--remove-orphans',
        )
        manifest = (deploy.app_dpath / 'compose.yaml').read_text()
        assert validation.kwargs['input'] == startup.kwargs['input'] == manifest
        env = startup.kwargs['env']
        assert env == validation.kwargs['env']
        assert env['APP_TEST_VALUE'] == 'compose-example-value'
        assert env['APP_TEST_FLAG'] == 'true'
        assert env['DOCKER_HOST'] == 'ssh://lexe-compose-example.exe.xyz'
        assert env['COMPOSE_DISABLE_ENV_FILE'] == '1'
        assert env['COMPOSE_PROFILES'] == ''
        assert env['PATH'] == '/tmp/test-bin'
        assert 'compose-example-value' not in str(startup.args)

    def test_config_failure_stops_before_startup_and_hides_values(self, deploy, capsys):
        value = 'example-private-value'
        with (
            patch(
                'lexe.deploy.sub_run',
                return_value=CompletedProcess(('docker',), 1, stdout=value, stderr=value),
            ) as docker,
            pytest.raises(click.ClickException, match=r'Compose config failed \(exit 1\)') as exc,
        ):
            deploy.run()
        docker.assert_called_once()
        assert docker.call_args.kwargs['capture'] is True
        assert docker.call_args.kwargs['check'] is False
        output = capsys.readouterr()
        assert value not in f'{exc.value}{output.out}{output.err}'

    @pytest.mark.parametrize('source', [{}, {'source': '~/data'}])
    def test_invalid_bind_source_stops_before_startup(self, deploy, source):
        model = {
            'services': {
                'web': {
                    'image': 'nginx:alpine',
                    'restart': 'unless-stopped',
                    'volumes': [{'type': 'bind', **source}],
                },
            },
        }
        with (
            patch(
                'lexe.deploy.sub_run',
                return_value=CompletedProcess(('docker',), 0, stdout=json.dumps(model)),
            ) as docker,
            pytest.raises(click.ClickException, match='Bind mounts need a VM path'),
        ):
            deploy.run()
        docker.assert_called_once()

    def test_missing_restart_policy_stops_before_startup(self, deploy):
        rendered = '{"services":{"web":{"image":"nginx:alpine"}}}'
        with (
            patch(
                'lexe.deploy.sub_run',
                return_value=CompletedProcess(('docker',), 0, stdout=rendered),
            ) as docker,
            pytest.raises(click.ClickException, match=r'Missing restart policy.*web'),
        ):
            deploy.run()

        docker.assert_called_once()
        assert 'config' in docker.call_args.args

    @pytest.mark.parametrize(
        ('manifest', 'error'),
        [
            ('services: {app: {build: .}}', 'requires registry images'),
            ('services: {app: {env_file: .env}}', 'requires a single self-contained file'),
            ('include: [other.yaml]\nservices: {}', 'does not support include'),
        ],
    )
    def test_rejects_unsupported_manifests_before_resolution(self, deploy, manifest, error):
        with (
            patch.object(Path, 'read_text', return_value=manifest),
            patch('lexe.environment.load', side_effect=AssertionError),
            patch('lexe.deploy.sub_run', side_effect=AssertionError),
            pytest.raises(click.ClickException, match=error),
        ):
            deploy.run()

    @pytest.fixture
    def compose_cli(self):
        if (
            not which('docker')
            or sub_run(
                'docker',
                'compose',
                'version',
                capture=True,
                check=False,
            ).returncode
        ):
            pytest.skip('Docker Compose is required to render the manifest')

    @pytest.mark.usefixtures('compose_cli')
    def test_local_compose_renders_relative_bind_for_vm(self, deploy):
        config = deploy.config.model_copy(update={'deploy': DeploymentConfig()})
        deploy = Deploy(ConfigOpts(config, deploy.opts))
        manifest = (
            'services:\n  web:\n    image: nginx:alpine\n'
            '    volumes: [./test:/test]\n'
            '    environment:\n      APP_VALUE: "${APP_VALUE:?required}"\n'
            '      APP_EMPTY: "${APP_EMPTY?required}"\n'
        )
        # The config command must work without an Engine, even with the Docker host set.
        env = {
            'DOCKER_HOST': 'unix:///lexe-validation-test.sock',
            'DOCKER_CONTEXT': '',
            'COMPOSE_PROJECT_NAME': deploy.app_name,
            'COMPOSE_DISABLE_ENV_FILE': '1',
            'APP_VALUE': 'one\n  two "quoted"\n',
            'APP_EMPTY': '',
        }
        result = deploy.run_compose('config', '--format', 'json', env=env, manifest=manifest)
        service = json.loads(result.stdout)['services']['web']
        assert service['volumes'][0]['source'] == '/srv/lexe/compose-example/test'
        assert service['environment'] == {'APP_VALUE': env['APP_VALUE'], 'APP_EMPTY': ''}
        assert resolve_environment(config) == {}

    @pytest.mark.usefixtures('compose_cli')
    def test_build_model_uses_server_restart_policy(self, tmp_path):
        (tmp_path / 'compose.yaml').write_text(
            'services:\n  web:\n    image: "${LEXE_IMAGE:?required}"\n    restart: always\n',
        )
        (tmp_path / 'compose.server.yaml').write_text(
            'services:\n  web:\n    restart: "${WEB_RESTART:?required}"\n',
        )
        config = LexeConfig.model_validate(
            {
                'project': {'path': tmp_path, 'name': 'restart-check', 'vm-host': 'demo-vm'},
                'services': {'web': {}},
            },
        )
        deploy = Deploy(ConfigOpts(config, CLIOpts()))
        env = deploy.compose_environment('unix:///lexe-validation-test.sock', {}) | {
            'LEXE_IMAGE': 'nginx:alpine',
            'WEB_RESTART': 'unless-stopped',
        }
        services = deploy.validate_compose_model(env, service_names=('web',))
        assert deploy.compose_restart_policy(services['web']) == ('unless-stopped', 0)

    @pytest.mark.parametrize(
        ('service', 'expected'),
        [
            (
                {
                    'restart': 'always',
                    'deploy': {'restart_policy': {'condition': 'on-failure', 'max_attempts': 2}},
                },
                ('on-failure', 2),
            ),
            ({'restart': 'always', 'deploy': {'restart_policy': {'delay': '5s'}}}, None),
            ({'deploy': {'restart_policy': {'condition': 'any'}}}, ('always', 0)),
            ({'deploy': {'restart_policy': {'condition': 'none'}}}, ('no', 0)),
            ({'restart': 'on-failure:3'}, ('on-failure', 3)),
        ],
    )
    def test_restart_policy_precedence(self, deploy, service, expected):
        assert deploy.compose_restart_policy(service) == expected

    @pytest.mark.usefixtures('compose_cli')
    @pytest.mark.parametrize(
        ('policy', 'missing'),
        [
            ('    restart: "no"\n', False),
            ('    deploy: {restart_policy: {condition: none}}\n', False),
            ('    deploy: {restart_policy: {delay: 5s}}\n', True),
            ('', True),
        ],
    )
    def test_local_compose_checks_dependency_policy(self, deploy, policy, missing):
        manifest = (
            'services:\n  web:\n    image: nginx:alpine\n'
            '    restart: unless-stopped\n    depends_on: [job]\n'
            f'  job:\n    image: busybox\n{policy}'
            '  inactive:\n    image: busybox\n    profiles: [maintenance]\n'
        )
        env = deploy.compose_environment('unix:///lexe-validation-test.sock', {})
        if missing:
            with pytest.raises(click.ClickException, match=r'Missing restart policy.*job'):
                deploy.validate_compose_model(env, manifest=manifest)
        else:
            services = deploy.validate_compose_model(env, manifest=manifest)
            assert set(services) == {'web', 'job'}

    @pytest.mark.usefixtures('compose_cli')
    @pytest.mark.parametrize(
        ('environment', 'error'),
        [
            ('{TEST_SECRET: "$LEXE_TEST_UNSET_6C1DA0"}', 'Missing Compose variables: LEXE_TEST'),
            (
                '{TEST_SECRET: "${LEXE_TEST_UNSET_6C1DA0:?private-error-text}"}',
                'Missing Compose variables: LEXE_TEST',
            ),
            (
                '{TEST_SECRET: "${LEXE_TEST_UNSET_6C1DA0:?}"}',
                'Missing Compose variables: LEXE_TEST',
            ),
            ('[LEXE_TEST_UNSET_6C1DA0]', 'unset pass-through environment variables'),
            ('{LEXE_TEST_UNSET_6C1DA0: null}', 'unset pass-through environment variables'),
        ],
    )
    def test_local_compose_fails_on_an_unset_environment_value(self, deploy, environment, error):
        manifest = f'services:\n  web:\n    image: nginx:alpine\n    environment: {environment}\n'
        with (
            patch.dict(environ, {'COMPOSE_PROGRESS': 'json', 'COMPOSE_ANSI': 'always'}),
            pytest.raises(click.ClickException, match=error) as exc,
        ):
            env = deploy.compose_environment('unix:///lexe-validation-test.sock', {})
            deploy.validate_compose_model(env, manifest=manifest)
        assert 'private-error-text' not in str(exc.value)


class TestSecretDeploymentStatus:
    @pytest.mark.parametrize('app', ['compose', 'flask'])
    def test_status_does_not_load_deployment_environment(self, app):
        config = LexeConfig.find_lexe(EXAMPLES_DPATH / app).model_copy(update={'public': None})
        with (
            patch.object(
                ExeDev,
                'host_ssh',
                autospec=True,
                return_value=CompletedProcess(('ssh',), 0, stdout='', stderr=''),
            ),
            patch(
                'lexe.status.sub_run',
                return_value=CompletedProcess(('docker',), 0, stdout='running\tweb\tUp\n'),
            ) as docker,
            patch('lexe.environment.load', side_effect=AssertionError),
        ):
            Status(ConfigOpts(config, CLIOpts())).run()
        assert docker.call_args.args[:3] == ('docker', 'container', 'ls')
