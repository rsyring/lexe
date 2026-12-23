from contextlib import nullcontext
from datetime import date
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
        assert calls[3] == (
            ('docker', 'pussh', 'hello:v2026-04-19-abcdef1', 'hello-vm.exe.xyz'),
            {'cwd': app_dpath, 'env': {'PATH': '/tmp/test-bin'}},
        )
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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
            return CompletedProcess(args, 0, stdout='', stderr='')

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
