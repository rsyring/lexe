from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import pytest

from lexe.config import CLIOpts, ConfigOpts, LexeConfig
from lexe.provision import ExeDev
from lexe.status import Status


def make_config_opts(*, healthcheck_url=None):
    config_data = {
        'project': {'path': Path('/example'), 'name': 'demo', 'vm-host': 'demo-vm'},
        'services': {'web': {}},
    }
    if healthcheck_url:
        config_data['public'] = {'healthcheck-url': healthcheck_url}

    return ConfigOpts(config=LexeConfig.model_validate(config_data), opts=CLIOpts())


class TestStatus:
    @pytest.fixture
    def ssh(self):
        with patch.object(
            ExeDev,
            'host_ssh',
            autospec=True,
            return_value=CompletedProcess(('ssh',), 0, stdout='', stderr=''),
        ) as ssh:
            yield ssh

    def test_run(self, capsys, ssh):
        config_opts = make_config_opts(healthcheck_url='https://demo.exe.xyz/health')

        with (
            patch.object(Status, 'latest_log_entry', return_value='latest entry'),
            patch('lexe.status.urlopen') as mock_urlopen,
            patch(
                'lexe.status.sub_run',
                return_value=CompletedProcess(
                    ('docker',),
                    0,
                    stdout='running\tweb\tUp (healthy)\nexited\tworker\tExited (1)\n',
                    stderr='',
                ),
            ) as docker,
        ):
            mock_urlopen.return_value.getcode.return_value = 200
            Status(config_opts=config_opts).run()

        assert ssh.call_args.args[1:] == ('demo-vm', 'true')
        assert docker.call_args.args[:3] == ('docker', 'container', 'ls')
        assert 'label=com.docker.compose.project=demo' in docker.call_args.args
        assert 'label=com.docker.compose.oneoff=False' in docker.call_args.args
        assert docker.call_args.kwargs['env']['DOCKER_HOST'] == 'ssh://demo-vm.exe.xyz'
        assert capsys.readouterr().out == (
            'App: demo\n'
            'VM host: demo-vm\n'
            'VM reachable: yes\n'
            'Compose project running: yes\n'
            'Compose status details:\n'
            'running\tweb\tUp (healthy)\n'
            'exited\tworker\tExited (1)\n'
            'Latest log entry: latest entry\n'
            'Healthcheck: healthy (200) https://demo.exe.xyz/health\n'
        )

    def test_run_when_unreachable(self, capsys, ssh):
        ssh.return_value.returncode = 255
        ssh.return_value.stderr = 'Permission denied (publickey).'
        with patch('lexe.status.sub_run') as docker:
            Status(config_opts=make_config_opts()).run()
        docker.assert_not_called()

        output = capsys.readouterr()
        assert output.err == 'Permission denied (publickey).\n'
        assert output.out == (
            'App: demo\n'
            'VM host: demo-vm\n'
            'VM reachable: no\n'
            'Compose project running: unknown (VM unreachable)\n'
            'Latest log entry: none\n'
            'Healthcheck: not configured\n'
        )

    def test_reports_docker_query_failure(self, capsys, ssh):
        with patch(
            'lexe.status.sub_run',
            return_value=CompletedProcess(
                ('docker',),
                1,
                stdout='',
                stderr='Host key verification failed.',
            ),
        ):
            Status(config_opts=make_config_opts()).run()

        output = capsys.readouterr()
        assert 'Compose project running: unknown (Docker status query failed)' in output.out
        assert 'Host key verification failed.' in output.err

    @pytest.mark.parametrize('rows', ['', 'exited\tworker\tExited (1)\n'])
    def test_reports_no_running_containers(self, capsys, ssh, rows):
        with patch(
            'lexe.status.sub_run',
            return_value=CompletedProcess(('docker',), 0, stdout=rows, stderr=''),
        ):
            Status(config_opts=make_config_opts()).run()

        assert 'Compose project running: no' in capsys.readouterr().out
