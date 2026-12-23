import json
from pathlib import Path
from shutil import which
from subprocess import CompletedProcess
from unittest.mock import patch

from click.testing import CliRunner
import pytest
import yaml

from lexe.cli import main
from lexe.procs import sub_run


IMAGE_ID = f'sha256:{"a" * 64}'
RELEASE = 'sample:v2026-12-23-abcdef0-dirty'
LITERAL = 'a literal $VALUE and $$\nsecond line\n'


class TestRun:
    @pytest.mark.parametrize(
        ('mode', 'drift'),
        (
            ('build', None),
            ('compose', None),
            ('compose', 'environment'),
            ('compose', 'mount'),
            ('compose', 'network'),
            ('compose', 'subpath'),
        ),
    )
    def test_runs_on_deployed_image(self, tmp_path, mode, drift):
        if (
            not which('docker')
            or sub_run('docker', 'compose', 'version', capture=True, check=False).returncode
        ):
            pytest.skip('Docker Compose is unavailable')

        info = {
            'Image': IMAGE_ID,
            'Config': {
                'Image': RELEASE if mode == 'build' else 'sample:latest',
                'Env': [f'APP_VALUE={LITERAL}', 'BASE=base', 'HTTP_PROXY=http://proxy.example'],
                'Labels': {'com.docker.compose.service': 'worker'},
            },
            'NetworkSettings': {'Networks': {'app-network': {}}},
            'HostConfig': {
                'Mounts': [
                    {
                        'Type': 'volume',
                        'Target': '/data',
                        'Source': 'app-data',
                        'VolumeOptions': {'Subpath': 'release'},
                    },
                ],
            },
            'Mounts': [
                {'Type': 'volume', 'Destination': '/data', 'Name': 'app-data', 'RW': True},
                {'Type': 'bind', 'Destination': '/files', 'Source': '/srv/app/files', 'RW': False},
                {'Type': 'volume', 'Destination': '/cache', 'Name': 'anonymous-cache', 'RW': True},
            ],
        }
        config = {
            'project': {'name': 'sample', 'vm-host': 'sample-vm', 'deploy-mode': mode},
            'run': {'service': 'unavailable'},
        }
        if mode == 'build':
            config['services'] = {'worker': {}, 'redis': {'deploy': 'contingent'}}
            (tmp_path / 'compose.server.yaml').write_text('services: {}\n')
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text(yaml.safe_dump(config))
        source = {
            'services': {
                'worker': {
                    'image': '${LEXE_IMAGE:?missing release}'
                    if mode == 'build'
                    else 'sample:latest',
                    'user': '1000:1000',
                    'working_dir': '/app',
                    'entrypoint': ['bootstrap', '$$COMMAND'],
                    'environment': {'APP_VALUE': '${LEXE_TEST_LITERAL:?value required}'},
                    'networks': {'default': {'aliases': ['worker-alias']}},
                    'volumes': [
                        {
                            'type': 'volume',
                            'source': 'data',
                            'target': '/data',
                            'volume': {'subpath': 'release'},
                        },
                        '/srv/app/files:/files:ro',
                    ],
                    'depends_on': ['redis'],
                    'ports': ['8000:8000'],
                    'post_start': [{'command': 'true'}],
                    'deploy': {'resources': {'limits': {'memory': '256M'}}},
                },
                'redis': {'image': 'redis:alpine'},
            },
            'volumes': {'data': {'name': 'app-data', 'driver_opts': {'type': 'local'}}},
            'networks': {'default': {'name': 'app-network', 'driver': 'bridge'}},
        }
        worker = source['services']['worker']
        if mode == 'build':
            (tmp_path / '.env').write_text('LEXE_TEST_DOTENV=secret-value\n')
            source['secrets'] = {'task-secret': {'environment': 'LEXE_TEST_DOTENV'}}
            worker['secrets'] = ['task-secret']
            worker['environment'].update(APP_OPTIONAL='${LEXE_TEST_OPTIONAL}', APP_PASSTHROUGH=None)
            info['Config']['Env'].append('APP_OPTIONAL=')
        if drift == 'mount':
            worker['volumes'].pop(0)
        if drift == 'network':
            source['networks']['default']['name'] = 'different-network'
        if drift == 'subpath':
            worker['volumes'][0]['volume']['subpath'] = 'wrong-release'
        (tmp_path / 'compose.yaml').write_text(yaml.safe_dump(source))

        def docker(*args, **kwargs):
            assert kwargs['env']['DOCKER_HOST'] == 'ssh://sample-vm.exe.xyz'
            if args[:3] == ('docker', 'container', 'ls'):
                assert 'label=com.docker.compose.oneoff=False' in args
                return CompletedProcess(args, 0, stdout='aabbcc\n')
            if args[:3] == ('docker', 'container', 'inspect'):
                return CompletedProcess(args, 0, stdout=json.dumps([info]))
            if args[:3] == ('docker', 'image', 'inspect'):
                assert args[-1] == IMAGE_ID
                return CompletedProcess(args, 0, stdout='[{"Config": {"Env": ["BASE=base"]}}]')
            if args[:3] == ('docker', 'volume', 'inspect'):
                labels = (
                    [{}, {'com.docker.volume.anonymous': ''}]
                    if drift == 'mount'
                    else [
                        {'com.docker.volume.anonymous': ''},
                    ]
                )
                return CompletedProcess(
                    args,
                    0,
                    stdout=json.dumps([{'Labels': data} for data in labels]),
                )

            assert args[:5] == ('docker', 'compose', '-p', 'sample', '--project-directory')
            assert args[5] == (str(tmp_path) if mode == 'build' else '/srv/lexe/sample')
            assert args[6] == '-f'
            assert not drift, 'Can only launch when the service environment matches'
            assert args[8:14] == ('run', '--rm', '--no-deps', '--pull', 'never', '--name')
            assert args[15:] == (
                '-T',
                '--',
                'worker',
                'tool',
                '--service',
                'arg with spaces',
                '--',
                '$?',
            )
            assert kwargs['check'] is False
            context = Path(args[7])
            assert context.stat().st_mode & 0o777 == 0o600
            assert 'a literal' not in context.read_text()
            result = sub_run(
                *args[:8],
                'config',
                '--format',
                'json',
                capture=True,
                cwd=kwargs['cwd'],
                env=kwargs['env'],
            )
            model = json.loads(result.stdout.replace('$$', '$'))
            assert set(model['services']) == {'worker'}
            task = model['services']['worker']
            assert task['image'] == IMAGE_ID
            expected_env = {'APP_VALUE': LITERAL, 'HTTP_PROXY': 'http://proxy.example'}
            if mode == 'build':
                expected_env.update(APP_OPTIONAL='', APP_PASSTHROUGH=None)
                assert model['secrets']['task-secret']['environment'] == 'LEXE_TEST_DOTENV'
                runtime_env = sub_run(
                    *args[:8],
                    'config',
                    '--environment',
                    capture=True,
                    cwd=kwargs['cwd'],
                    env=kwargs['env'],
                )
                assert 'LEXE_TEST_DOTENV=secret-value' in runtime_env.stdout
            assert task['environment'] == expected_env
            assert task['entrypoint'] == ['bootstrap', '$COMMAND']
            assert task['user'] == '1000:1000'
            assert task['working_dir'] == '/app'
            assert task['healthcheck'] == {'disable': True}
            assert task['deploy']['resources']['limits']['memory'] == '268435456'
            assert not {'ports', 'depends_on', 'post_start'} & task.keys()
            assert task['networks']['default'] in (None, {})
            assert model['networks']['default']['external'] is True
            assert model['volumes']['data'] == {'name': 'app-data', 'external': True}
            assert task['volumes'][1]['bind'].get('create_host_path', False) is False
            return CompletedProcess(args, 42)

        with patch('lexe.run.sub_run', side_effect=docker) as process:
            result = CliRunner().invoke(
                main,
                [
                    '--config-fpath',
                    str(config_fpath),
                    'run',
                    '--service',
                    'worker',
                    '--no-tty',
                    '--',
                    'tool',
                    '--service',
                    'arg with spaces',
                    '--',
                    '$?',
                ],
                env={'LEXE_TEST_LITERAL': 'different' if drift == 'environment' else LITERAL},
            )
        if drift:
            assert result.exit_code == 1
            assert {
                'environment': 'Service environment differs from deployment',
                'mount': 'A deployed named volume is missing',
                'network': 'Service networks differ from',
                'subpath': 'Service mounts differ from deployment',
            }[drift] in result.stderr
            assert 'different' not in result.stderr
            assert process.call_count == (4 if drift == 'mount' else 3)
            return

        assert result.exit_code == 42, result.exception or result.output
        assert result.stdout == ''
        assert 'Running sample/worker as sample-worker-run-' in result.stderr
        assert not Path(process.call_args.args[7]).exists()

    @pytest.mark.parametrize(
        ('run_config', 'error'),
        (
            ({}, 'sample/web: Service is not deployed'),
            ({'service': 'worker'}, 'sample/worker: Service containers use different images'),
        ),
    )
    def test_requires_an_unambiguous_service(self, tmp_path, run_config, error):
        config_fpath = tmp_path / 'lexe.yaml'
        config_fpath.write_text(
            yaml.safe_dump(
                {
                    'project': {'name': 'sample', 'vm-host': 'sample'},
                    'services': {'worker': {}},
                    'run': run_config,
                },
            ),
        )
        containers = [
            {'Image': image_id, 'Config': {'Labels': {'com.docker.compose.service': 'worker'}}}
            for image_id in (IMAGE_ID, f'sha256:{"b" * 64}')
        ]

        with patch(
            'lexe.run.sub_run',
            side_effect=[
                CompletedProcess((), 0, stdout='one\ntwo\n'),
                CompletedProcess((), 0, stdout=json.dumps(containers)),
            ],
        ) as docker:
            result = CliRunner().invoke(main, ['--config-fpath', str(config_fpath), 'run', 'tool'])

        assert result.exit_code == 1
        assert error in result.output
        assert docker.call_count == 2
