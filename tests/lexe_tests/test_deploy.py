from contextlib import nullcontext
from datetime import date
import json
from pathlib import Path
from subprocess import DEVNULL, CalledProcessError, CompletedProcess
from unittest.mock import patch

import click
import pytest

from lexe.config import CLIOpts, ConfigOpts, LexeConfig
from lexe.deploy import Deploy


class FakeDate:
    @staticmethod
    def today() -> date:
        return date(2026, 4, 19)


def make_config_opts(app_dpath, *, services=None) -> ConfigOpts:
    config = LexeConfig.model_validate(
        {
            'project': {'path': app_dpath, 'name': 'hello', 'vm-host': 'hello-vm'},
            'services': services or {'web': {}},
        },
    )
    return ConfigOpts(config=config, opts=CLIOpts())


def successful_deploy_command(args):
    stdout = ''
    if args[6:9] == ('config', '--format', 'json'):
        services = {name: {'restart': 'unless-stopped'} for name in args[9:]}
        stdout = json.dumps({'services': services})
    return CompletedProcess(args, 0, stdout=stdout, stderr='')


class TestDeploy:
    @pytest.fixture
    def app_dpath(self):
        return Path(__file__).resolve().parents[2] / 'examples' / 'hello'

    def test_run(self, app_dpath, capsys):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(
                    args,
                    0,
                    stdout='NAME SERVICE STATUS\nhello-web-1 web running(healthy)\n',
                    stderr='',
                )
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(config_opts=make_config_opts(app_dpath)).run()

        image_ref = 'hello:v2026-04-19-abcdef1'
        compose_env = {
            'COMPOSE_PROJECT_NAME': 'hello',
            'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
            'DOCKER_CONTEXT': '',
            'LEXE_IMAGE': image_ref,
        }

        assert calls == [
            ((('git', 'status', '--short')), {'capture': True, 'cwd': app_dpath}),
            ((('git', 'rev-parse', 'HEAD')), {'capture': True, 'cwd': app_dpath}),
            (
                (
                    'docker',
                    'compose',
                    '-f',
                    'compose.yaml',
                    '-f',
                    'compose.server.yaml',
                    'config',
                    '--format',
                    'json',
                    'web',
                ),
                {
                    'cwd': app_dpath,
                    'env': compose_env,
                    'capture': True,
                    'check': False,
                    'stdin': DEVNULL,
                },
            ),
            ((('docker', 'build', '-t', image_ref, '.')), {'cwd': app_dpath}),
            ((('docker', 'pussh', image_ref, 'hello-vm.exe.xyz')), {'cwd': app_dpath, 'env': {}}),
            (
                (
                    (
                        'docker',
                        'compose',
                        '-f',
                        'compose.yaml',
                        '-f',
                        'compose.server.yaml',
                        'up',
                        '-d',
                        '--wait',
                        '--wait-timeout',
                        '90',
                        '--force-recreate',
                        '--remove-orphans',
                        'web',
                    )
                ),
                {'cwd': app_dpath, 'env': compose_env, 'capture': False, 'check': True},
            ),
            (
                (
                    (
                        'docker',
                        'compose',
                        '-f',
                        'compose.yaml',
                        '-f',
                        'compose.server.yaml',
                        'ps',
                    )
                ),
                {'cwd': app_dpath, 'env': compose_env, 'capture': True, 'check': True},
            ),
        ]
        assert capsys.readouterr().out == (
            'Loaded lexe config for hello (hello-vm).\n'
            f'Deploying {image_ref} to hello-vm.exe.xyz.\n'
            'Building image locally...\n'
            'Transferring image to remote VM...\n'
            'Starting services on remote VM...\n'
            'Remote compose status:\n'
            'NAME SERVICE STATUS\n'
            'hello-web-1 web running(healthy)\n'
            'Deploy complete.\n'
        )

    def test_run_starts_contingent_services_before_always_services(self, app_dpath):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={
                        'db': {'deploy': 'contingent'},
                        'web': {},
                        'schedule': {},
                    },
                ),
            ).run()

        contingent_call = (
            (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'up',
                '-d',
                '--wait',
                '--wait-timeout',
                '90',
                '--no-recreate',
                '--remove-orphans',
                'db',
            ),
            {
                'cwd': app_dpath,
                'capture': False,
                'check': True,
                'env': {
                    'COMPOSE_PROJECT_NAME': 'hello',
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                    'LEXE_IMAGE': 'hello:v2026-04-19-abcdef1',
                },
            },
        )
        always_call = (
            (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'up',
                '-d',
                '--wait',
                '--wait-timeout',
                '90',
                '--force-recreate',
                '--remove-orphans',
                'web',
                'schedule',
            ),
            {
                'cwd': app_dpath,
                'capture': False,
                'check': True,
                'env': {
                    'COMPOSE_PROJECT_NAME': 'hello',
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                    'LEXE_IMAGE': 'hello:v2026-04-19-abcdef1',
                },
            },
        )

        assert contingent_call in calls
        assert always_call in calls
        assert calls.index(contingent_call) < calls.index(always_call)

    def test_missing_restart_policies_stop_before_build(self, app_dpath, capsys):
        model = {
            'services': {'web': {}, 'cache': {'restart': ''}, 'job': {'restart': 'no'}},
            'private': 'rendered-secret-value',
        }
        results = [
            CompletedProcess((), 0, stdout=''),
            CompletedProcess((), 0, stdout='abcdef1234567890'),
            CompletedProcess((), 0, stdout=json.dumps(model)),
        ]
        with (
            patch('lexe.deploy.sub_run', side_effect=results) as command,
            pytest.raises(click.ClickException, match='services cache, web') as failure,
        ):
            Deploy(make_config_opts(app_dpath)).run()

        assert command.call_count == 3
        assert command.call_args.args[-4:] == ('config', '--format', 'json', 'web')
        assert command.call_args.kwargs['capture'] is True
        assert command.call_args.kwargs['check'] is False
        output = capsys.readouterr()
        assert 'rendered-secret-value' not in f'{failure.value}{output.out}{output.err}'

    def test_build_without_env_config_preserves_unset_values(self, app_dpath):
        def run(*args, **kwargs):
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890')
            if args[-4:] == ('config', '--format', 'json', 'web'):
                model = {'services': {'web': {'restart': 'no', 'environment': {'OPTIONAL': None}}}}
                return CompletedProcess(
                    args,
                    0,
                    stdout=json.dumps(model),
                    stderr='The "OPTIONAL" variable is not set. Defaulting to a blank string.',
                )
            return CompletedProcess(args, 0, stdout='')

        with patch('lexe.deploy.sub_run', side_effect=run) as command:
            Deploy(make_config_opts(app_dpath)).run()

        assert any(call.args[:2] == ('docker', 'build') for call in command.call_args_list)

    @pytest.mark.parametrize(
        ('compose_error', 'message'),
        [
            (
                'Additional property private-value is not allowed',
                r'Compose config failed \(exit 1\)',
            ),
            (
                (
                    'error while interpolating services.web.environment.DB: '
                    'required variable DB_PASSWORD is missing a value: private-value'
                ),
                'Missing Compose variables: DB_PASSWORD',
            ),
        ],
    )
    def test_build_config_failure(self, app_dpath, capsys, compose_error, message):
        warning = 'The "OPTIONAL" variable is not set. Defaulting to a blank string.'
        results = [
            CompletedProcess((), 0, stdout=''),
            CompletedProcess((), 0, stdout='abcdef1234567890'),
            CompletedProcess((), 1, stderr=f'{warning}\n{compose_error}\n'),
        ]
        with (
            patch('lexe.deploy.sub_run', side_effect=results) as command,
            pytest.raises(click.ClickException, match=message) as failure,
        ):
            Deploy(make_config_opts(app_dpath)).run()

        assert command.call_count == 3
        if 'Compose config failed' in str(failure.value):
            assert 'config --quiet' in str(failure.value)
        output = capsys.readouterr()
        details = f'{failure.value}{output.out}{output.err}'
        assert 'OPTIONAL' not in details
        assert 'private-value' not in details

    @pytest.mark.parametrize('outcome', ['matching', 'drift', 'inspect_failed'])
    def test_reused_contingent_restart_policy(self, app_dpath, capsys, outcome):
        model = {
            'services': {
                'db': {
                    'deploy': {'restart_policy': {'condition': 'on-failure', 'max_attempts': 3}},
                },
                'web': {'restart': 'unless-stopped'},
            },
        }

        def run(*args, **kwargs):
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890')
            if args[-5:] == ('config', '--format', 'json', 'db', 'web'):
                return CompletedProcess(args, 0, stdout=json.dumps(model))
            if args[:3] == ('docker', 'container', 'ls'):
                assert 'label=com.docker.compose.project=hello' in args
                assert 'label=com.docker.compose.oneoff=False' in args
                return CompletedProcess(args, 0, stdout='db-1\tdb\ndb-2\tdb\nweb-1\tweb\n')
            if args[:3] == ('docker', 'container', 'inspect'):
                assert args[-2:] == ('db-1', 'db-2')
                assert kwargs['env'] == {
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                }
                if outcome == 'inspect_failed':
                    raise CalledProcessError(1, args, stderr='private Docker error')
                retries = 1 if outcome == 'drift' else 3
                return CompletedProcess(
                    args,
                    0,
                    stdout=f'db-1\ton-failure\t3\ndb-2\ton-failure\t{retries}\n',
                )
            return CompletedProcess(args, 0, stdout='')

        with patch('lexe.deploy.sub_run', side_effect=run) as command:
            Deploy(
                make_config_opts(app_dpath, services={'db': {'deploy': 'contingent'}, 'web': {}}),
            ).run()

        calls = [call.args for call in command.call_args_list]
        startup = next(i for i, args in enumerate(calls) if '--force-recreate' in args)
        inspection = next(
            i for i, args in enumerate(calls) if args[:3] == ('docker', 'container', 'inspect')
        )
        assert startup < inspection
        output = capsys.readouterr()
        assert 'Deploy complete.' in output.out
        if outcome == 'matching':
            assert not output.err
        elif outcome == 'drift':
            assert 'Contingent services db retain a different restart policy' in output.err
            assert 'lexe deploy --restart-all' in output.err
        else:
            assert 'Could not verify restart policies' in output.err
            assert 'private Docker error' not in output.err

    def test_run_stops_exclusive_services_before_pre_start_hooks(self, app_dpath):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={
                        'db': {'deploy': 'contingent'},
                        'web': {'deploy': 'exclusive'},
                        'worker': {'hooks': {'start-pre': 'echo pre'}},
                    },
                ),
            ).run()

        stop_call = (
            (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'stop',
                'web',
            ),
            {
                'cwd': app_dpath,
                'capture': False,
                'check': True,
                'env': {
                    'COMPOSE_PROJECT_NAME': 'hello',
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                    'LEXE_IMAGE': 'hello:v2026-04-19-abcdef1',
                },
            },
        )
        hook_call = (
            (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'run',
                '--rm',
                '--env',
                'LEXE_HOOK_NAME=pre-start',
                '--entrypoint',
                'sh',
                'worker',
                '-lc',
                'echo pre',
            ),
            {
                'cwd': app_dpath,
                'env': {
                    'COMPOSE_PROJECT_NAME': 'hello',
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                    'LEXE_IMAGE': 'hello:v2026-04-19-abcdef1',
                },
                'capture': True,
                'check': True,
            },
        )

        assert stop_call in calls
        assert hook_call in calls
        assert calls.index(stop_call) < calls.index(hook_call)

    def test_run_restart_all_restarts_contingent_services(self, app_dpath):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={
                        'db': {'deploy': 'contingent'},
                        'web': {},
                    },
                ),
                restart_all=True,
            ).run()

        assert not any(args[:2] == ('docker', 'container') for args, _ in calls)
        assert (
            (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'up',
                '-d',
                '--wait',
                '--wait-timeout',
                '90',
                '--force-recreate',
                '--remove-orphans',
                'db',
            ),
            {
                'cwd': app_dpath,
                'capture': False,
                'check': True,
                'env': {
                    'COMPOSE_PROJECT_NAME': 'hello',
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                    'LEXE_IMAGE': 'hello:v2026-04-19-abcdef1',
                },
            },
        ) in calls

    def test_run_requires_clean_git_worktree_by_default(self, app_dpath):
        def fake_sub_run(*args, **kwargs):
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout=' M Dockerfile\n', stderr='')
            raise AssertionError('unexpected command')

        with (
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            pytest.raises(Exception, match='Git working tree is dirty'),
        ):
            Deploy(config_opts=make_config_opts(app_dpath)).run()

    def test_run_requires_direct_deploy_service(self, app_dpath):
        def fake_sub_run(*args, **kwargs):
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            raise AssertionError('unexpected command')

        with (
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            pytest.raises(Exception, match='No services are configured for direct deploy'),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={'db': {'deploy': 'contingent'}},
                ),
            ).run()

    def test_run_accepts_exclusive_service_as_direct_deploy_target(self, app_dpath):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={'web': {'deploy': 'exclusive'}},
                ),
            ).run()

        assert (
            (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'up',
                '-d',
                '--wait',
                '--wait-timeout',
                '90',
                '--force-recreate',
                '--remove-orphans',
                'web',
            ),
            {
                'cwd': app_dpath,
                'capture': False,
                'check': True,
                'env': {
                    'COMPOSE_PROJECT_NAME': 'hello',
                    'DOCKER_HOST': 'ssh://hello-vm.exe.xyz',
                    'DOCKER_CONTEXT': '',
                    'LEXE_IMAGE': 'hello:v2026-04-19-abcdef1',
                },
            },
        ) in calls

    def test_run_appends_dirty_suffix_when_allowed(self, app_dpath, capsys):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout=' M Dockerfile\n', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(config_opts=make_config_opts(app_dpath), allow_dirty=True).run()

        image_ref = 'hello:v2026-04-19-abcdef1-dirty'
        assert ('docker', 'build', '-t', image_ref, '.') in [call[0] for call in calls]
        assert f'Deploying {image_ref} to hello-vm.exe.xyz.\n' in capsys.readouterr().out

    def test_pussh_uses_the_shared_ssh_wrapper(self, app_dpath):
        key_fpath = app_dpath / 'test-key'
        opts = CLIOpts(ssh_ident_fpath=key_fpath, no_ssh_host_key_check=True)

        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch(
                'lexe.deploy.docker_client_env',
                return_value=nullcontext({'PATH': '/tmp/test-bin'}),
            ) as docker_env,
        ):
            Deploy(
                ConfigOpts(
                    config=make_config_opts(app_dpath).config,
                    opts=opts,
                ),
            ).run()

        docker_env.assert_called_once_with('hello-vm.exe.xyz', opts)
        assert (
            ('docker', 'pussh', 'hello:v2026-04-19-abcdef1', 'hello-vm.exe.xyz'),
            {'cwd': app_dpath, 'env': {'PATH': '/tmp/test-bin'}},
        ) in calls
        compose_calls = [kwargs for args, kwargs in calls if args[:2] == ('docker', 'compose')]
        assert compose_calls
        assert all(kwargs['env']['PATH'] == '/tmp/test-bin' for kwargs in compose_calls)

    def test_run_executes_hooks_for_direct_deploy_services_only(self, app_dpath, capsys):
        calls = []

        def fake_sub_run(*args, **kwargs):
            calls.append((args, kwargs))
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[-1] == 'ps':
                return CompletedProcess(args, 0, stdout='', stderr='')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={
                        'db': {
                            'deploy': 'contingent',
                            'hooks': {'start-pre': 'echo skip'},
                        },
                        'web': {'hooks': {'start-pre': 'echo pre'}},
                        'worker': {'hooks': {'start-post': [['python', '-c', 'print(1)']]}},
                    },
                ),
            ).run()

        hook_calls = [call[0] for call in calls if 'run' in call[0]]
        assert (
            'docker',
            'compose',
            '-f',
            'compose.yaml',
            '-f',
            'compose.server.yaml',
            'run',
            '--rm',
            '--env',
            'LEXE_HOOK_NAME=pre-start',
            '--entrypoint',
            'sh',
            'web',
            '-lc',
            'echo pre',
        ) in hook_calls
        assert (
            'docker',
            'compose',
            '-f',
            'compose.yaml',
            '-f',
            'compose.server.yaml',
            'run',
            '--rm',
            '--env',
            'LEXE_HOOK_NAME=post-start',
            '--entrypoint',
            'python',
            'worker',
            '-c',
            'print(1)',
        ) in hook_calls
        assert not any(call[-3] == 'db' for call in hook_calls)
        assert 'Running pre-start hook 1 on service web: echo pre\n' in capsys.readouterr().out

    def test_post_start_hook_failure_is_reported(self, app_dpath, capsys):
        def fake_sub_run(*args, **kwargs):
            if args == ('git', 'status', '--short'):
                return CompletedProcess(args, 0, stdout='', stderr='')
            if args == ('git', 'rev-parse', 'HEAD'):
                return CompletedProcess(args, 0, stdout='abcdef1234567890\n', stderr='')
            if args[:8] == (
                'docker',
                'compose',
                '-f',
                'compose.yaml',
                '-f',
                'compose.server.yaml',
                'run',
                '--rm',
            ):
                return CompletedProcess(args, 12, stdout='bad stdout\n', stderr='bad stderr\n')
            return successful_deploy_command(args)

        with (
            patch('lexe.deploy.date', FakeDate),
            patch('lexe.deploy.sub_run', side_effect=fake_sub_run),
            patch(
                'lexe.deploy.docker_host_url',
                return_value=nullcontext('ssh://hello-vm.exe.xyz'),
            ),
            patch('lexe.deploy.docker_client_env', return_value=nullcontext({})),
        ):
            Deploy(
                config_opts=make_config_opts(
                    app_dpath,
                    services={'web': {'hooks': {'start-post': 'echo post'}}},
                ),
            ).run()

        assert (
            'Post-start hook 1 failed on service web with exit code 12.\n'
            in capsys.readouterr().out
        )
