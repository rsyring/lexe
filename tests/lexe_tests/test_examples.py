from functools import partial
from hashlib import blake2s
import json
from os import close, read, write
from pathlib import Path
from pty import openpty
from select import select
from shutil import copytree
from socket import gethostname
from subprocess import Popen
from sys import executable
from time import monotonic
from urllib.request import urlopen

from click.testing import CliRunner
import pytest
import yaml

from lexe.cli import main
from lexe.config import ConfigOpts, LexeConfig
from lexe.deploy import Deploy
from lexe.procs import sub_run
from lexe.provision import APT_UPDATE_CONFIG, Destroy, ExeDev, Provision
from lexe.run import Run


REPO_DPATH = Path(__file__).resolve().parents[2]
HELLO_APP_DPATH = REPO_DPATH / 'examples' / 'hello'
FLASK_APP_DPATH = REPO_DPATH / 'examples' / 'flask'
COMPOSE_APP_DPATH = REPO_DPATH / 'examples' / 'compose'


def run_cli(config_fpath, command):
    result = CliRunner().invoke(
        main,
        [
            '--config-fpath',
            str(config_fpath),
            '--no-ssh-host-key-check',
            command,
        ],
        env={'LEXE_SSH_KEY': None, 'LEXE_NO_SSH_HOST_KEY_CHECK': None},
    )
    assert result.exit_code == 0, result.output
    return result.output


def worktree_suffix(worktree_dpath: Path) -> str:
    worktree = f'{gethostname()}\0{worktree_dpath}'
    return blake2s(worktree.encode(), digest_size=6).hexdigest()


@pytest.fixture
def integration_config_fpath(app_dpath, tmp_path):
    config = yaml.safe_load((app_dpath / 'lexe.yaml').read_text())
    project = config['project']
    suffix = worktree_suffix(REPO_DPATH)
    original_vm = project['vm-host']
    vm_name = f'{original_vm}-{suffix}'
    project['vm-host'] = vm_name
    # Build-mode examples share the workstation Docker daemon before the image is pushed.
    if project.get('deploy-mode', 'build') == 'build':
        project['name'] = f'{project["name"]}-{suffix}'
    if healthcheck_url := config.get('public', {}).get('healthcheck-url'):
        config['public']['healthcheck-url'] = healthcheck_url.replace(
            f'://{original_vm}.exe.xyz',
            f'://{vm_name}.exe.xyz',
            1,
        )

    config_fpath = tmp_path / 'lexe.yaml'
    config_fpath.write_text(yaml.safe_dump(config))
    return config_fpath


@pytest.fixture
def integration_config(app_dpath, integration_config_fpath):
    config = LexeConfig.from_yaml(integration_config_fpath)
    # Keep local image builds in the example directory so Git sees the real worktree.
    project = config.project.model_copy(update={'path': app_dpath})
    return config.model_copy(update={'project': project})


@pytest.fixture
def provisioned_app(integration_config, integration_cli_opts):
    config_opts = ConfigOpts(config=integration_config, opts=integration_cli_opts)
    exe_dev = ExeDev(opts=integration_cli_opts)
    vm_name = integration_config.project.vm_host
    if vm_name in exe_dev.list_vms():
        pytest.fail(f'Integration tests require a fresh VM. {vm_name!r} already exists.')
    # Only register cleanup after an explicit create succeeds. Provision can reuse a VM.
    exe_dev.create_vm(vm_name)
    try:
        Provision(config_opts, exe_dev=exe_dev).run()
        yield config_opts
    finally:
        Destroy(config_opts, exe_dev=exe_dev).run()


class TestIntegrationConfig:
    def test_worktree_suffix(self):
        first_dpath = Path('/worktrees/first')
        first_suffix = worktree_suffix(first_dpath)
        assert worktree_suffix(first_dpath) == first_suffix
        assert worktree_suffix(Path('/worktrees/second')) != first_suffix

    @pytest.mark.parametrize('app_dpath', (HELLO_APP_DPATH, FLASK_APP_DPATH, COMPOSE_APP_DPATH))
    def test_worktree_names(self, app_dpath, integration_config):
        original = LexeConfig.find_lexe(app_dpath)
        project = integration_config.project
        suffix = worktree_suffix(REPO_DPATH)
        assert project.path == original.project.path
        assert project.vm_host == f'{original.project.vm_host}-{suffix}'
        if project.deploy_mode == 'build':
            assert project.name == f'{original.project.name}-{suffix}'
        else:
            assert project.name == original.project.name
        if original.public and original.public.healthcheck_url:
            expected_url = f'https://{project.vm_host}.exe.xyz/'
            assert integration_config.public.healthcheck_url == expected_url


@pytest.mark.integration
class TestHello:
    @pytest.fixture
    def app_dpath(self):
        return HELLO_APP_DPATH

    def test_deploy(self, provisioned_app):
        Deploy(provisioned_app, allow_dirty=True).run()

    def test_automatic_host_updates(self, provisioned_app):
        exe_dev = ExeDev(opts=provisioned_app.opts)
        vm_name = provisioned_app.config.project.vm_host
        run = partial(exe_dev.host_ssh, vm_name, capture=True)
        timers = ('apt-daily.timer', 'apt-daily-upgrade.timer')
        expected_settings = {
            'APT::Periodic::Enable=1',
            'APT::Periodic::Update-Package-Lists=1',
            'APT::Periodic::Unattended-Upgrade=1',
            'Unattended-Upgrade::OnlyOnACPower=false',
            'Unattended-Upgrade::Automatic-Reboot=true',
            'Unattended-Upgrade::Automatic-Reboot-WithUsers=true',
            'Unattended-Upgrade::Automatic-Reboot-Time=03:30',
        }
        expected_origins = {
            '${distro_id}:${distro_codename}',
            '${distro_id}:${distro_codename}-security',
            '${distro_id}:${distro_codename}-updates',
            '${distro_id}ESMApps:${distro_codename}-apps-security',
            '${distro_id}ESM:${distro_codename}-infra-security',
        }

        def assert_updates_scheduled() -> None:
            effective = run(
                'sudo',
                '-n',
                'apt-config',
                'dump',
                '--format',
                '%f=%v%n',
                'APT::Periodic',
                'Unattended-Upgrade',
            ).stdout.splitlines()
            assert expected_settings <= set(effective)
            origins_prefix = 'Unattended-Upgrade::Allowed-Origins::='
            assert {
                line.removeprefix(origins_prefix)
                for line in effective
                if line.startswith(origins_prefix)
            } == expected_origins
            assert not any(
                line.startswith('Unattended-Upgrade::Origins-Pattern::=') for line in effective
            )

            for timer in timers:
                output = run(
                    'systemctl',
                    'show',
                    '--property=ActiveState,UnitFileState,NextElapseUSecRealtime,Unit',
                    timer,
                ).stdout
                properties = dict(line.split('=', 1) for line in output.splitlines())
                assert properties['UnitFileState'] == 'enabled', timer
                assert properties['ActiveState'] == 'active', timer
                assert properties['NextElapseUSecRealtime'] not in ('', 'n/a', '0'), timer

                service = timer.replace('.timer', '.service')
                assert properties['Unit'] == service
                load_state = run('systemctl', 'show', '--property=LoadState', '--value', service)
                assert load_state.stdout.strip() == 'loaded', service

        assert_updates_scheduled()
        run('sudo', '-n', 'systemctl', 'disable', '--now', *timers)
        dry_run = run('sudo', '-n', 'env', 'LC_ALL=C', 'unattended-upgrade', '--dry-run', '-v')
        assert 'Allowed origins are:' in dry_run.stdout + dry_run.stderr

        run(
            'sudo',
            '-n',
            'tee',
            APT_UPDATE_CONFIG,
            input='APT::Periodic::Enable "0";\n',
        )
        Provision(provisioned_app, exe_dev=exe_dev).run()
        assert_updates_scheduled()


@pytest.mark.integration
class TestFlask:
    @pytest.fixture
    def app_dpath(self):
        return FLASK_APP_DPATH

    def test_deploy(self, provisioned_app, integration_config_fpath):
        Deploy(provisioned_app, allow_dirty=True).run()

        config = provisioned_app.config
        response = (
            urlopen(f'https://{config.project.vm_host}.exe.xyz:8000/', timeout=10).read().decode()
        )
        assert 'Hello, World!' in response
        assert '<pre>' in response
        assert 'pre-start (env-config received)' in response
        assert 'app.py startup' in response
        assert 'post-start (env-config received)' in response
        exe_dev = ExeDev(opts=provisioned_app.opts)
        exe_dev.host_ssh(
            config.project.vm_host,
            'docker',
            'exec',
            f'{config.project.name}-web-1',
            'sh',
            '-c',
            'test "$APP_TEST_VALUE" = flask-example-value',
        )
        assert (
            response.index('pre-start')
            < response.index('app.py startup')
            < response.index('post-start')
        )
        assert (
            Run(
                provisioned_app,
                ('sh', '-ec', 'test "$APP_TEST_VALUE" = flask-example-value; exit 7'),
                entrypoint='',
                no_tty=True,
            ).run()
            == 7
        )
        assert (
            Run(provisioned_app, ('redis-cli', '-h', 'redis', 'ping'), service='redis').run() == 0
        )

        status = run_cli(integration_config_fpath, 'status')
        assert 'VM reachable: yes' in status
        assert 'Compose project running: yes' in status
        assert 'Healthcheck: healthy (200)' in status


@pytest.mark.integration
class TestCompose:
    @pytest.fixture
    def app_dpath(self, tmp_path):
        return copytree(COMPOSE_APP_DPATH, tmp_path, dirs_exist_ok=True)

    def check_interactive_task(self, config_fpath, exe_dev, vm_name):
        command = (
            'trap "exit 130" INT; test -t 0; test -t 1; '
            'printf "task ready\\n"; '
            'while read -r line; do printf "read:%s\\n" "$line"; done'
        )
        master, slave = openpty()
        try:
            with Popen(
                (
                    executable,
                    '-B',
                    '-c',
                    'from lexe.cli import main; main()',
                    '--config-fpath',
                    config_fpath,
                    '--no-ssh-host-key-check',
                    'run',
                    '--',
                    'sh',
                    '-ec',
                    command,
                ),
                stdin=slave,
                stdout=slave,
                stderr=slave,
            ) as process:
                try:
                    output = b''
                    for expected, reply in ((b'task ready', b'ping\n'), (b'read:ping', b'\x03')):
                        deadline = monotonic() + 15
                        while expected not in output:
                            timeout = max(0, deadline - monotonic())
                            assert select([master], [], [], timeout)[0], output
                            output += read(master, 4096)
                        if expected == b'task ready':
                            services = ('compose-example-web-1', 'compose-example-orphan-1')
                            exe_dev.host_ssh(vm_name, 'docker', 'stop', *services)
                            try:
                                status = run_cli(config_fpath, 'status')
                                assert 'Compose project running: no' in status
                            finally:
                                exe_dev.host_ssh(vm_name, 'docker', 'start', *services)
                        write(master, reply)
                    assert process.wait(timeout=10) == 130, output
                finally:
                    if process.poll() is None:
                        process.terminate()
        finally:
            close(slave)
            close(master)

    def test_deploy_and_redeploy(self, provisioned_app, integration_config_fpath):
        config = provisioned_app.config
        vm_name = config.project.vm_host
        exe_dev = ExeDev(opts=provisioned_app.opts)
        container = 'compose-example-web-1'

        compose_fpath = config.project.path / 'compose.yaml'
        compose_model = yaml.safe_load(compose_fpath.read_text())
        web = compose_model['services']['web']
        web['environment'].update(
            APP_TEST_EMPTY='${APP_TEST_EMPTY?required}',
            APP_TEST_LITERAL='${APP_TEST_LITERAL:?required}',
        )
        compose_model['services']['orphan'] = {'image': 'redis:7-alpine', 'restart': 'no'}
        compose_fpath.write_text(yaml.safe_dump(compose_model))

        env_fpath = config.project.path / 'env-config.yaml'
        env_model = yaml.safe_load(env_fpath.read_text())
        selected_profile = env_model['profile']['compose-example']
        literal = 'line one with $HOME and "quotes"\nline two\n'
        selected_profile.update(APP_TEST_EMPTY='', APP_TEST_LITERAL=literal)
        env_fpath.write_text(yaml.safe_dump(env_model))

        run_cli(integration_config_fpath, 'deploy')
        inspected = exe_dev.host_ssh(vm_name, 'docker', 'inspect', container, capture=True)
        info = json.loads(inspected.stdout)[0]
        first_id = info['Id']
        assert 'APP_TEST_VALUE=compose-example-value' in info['Config']['Env']
        assert 'APP_TEST_EMPTY=' in info['Config']['Env']
        assert f'APP_TEST_LITERAL={literal}' in info['Config']['Env']
        assert info['State']['Health']['Status'] == 'healthy'
        assert any(mount['Source'] == '/srv/lexe/compose-example/files' for mount in info['Mounts'])
        exe_dev.host_ssh(
            vm_name,
            'docker',
            'exec',
            container,
            'sh',
            '-ec',
            'echo preserved > /data/marker; echo preserved > /files/marker',
        )

        redis_image = exe_dev.host_ssh(
            vm_name,
            'docker',
            'inspect',
            '--format',
            '{{.Image}}',
            'compose-example-orphan-1',
            capture=True,
        ).stdout.strip()
        exe_dev.host_ssh(vm_name, 'docker', 'image', 'tag', redis_image, web['image'])
        payload = b'one-off stdin\0with a trailing newline\n'
        network = 'compose-example_default'
        try:
            compose_model['networks'] = {
                'default': {'driver_opts': {'com.docker.network.driver.mtu': '1400'}},
            }
            compose_fpath.write_text(yaml.safe_dump(compose_model))
            result = sub_run(
                executable,
                '-B',
                '-c',
                'from lexe.cli import main; main()',
                '--config-fpath',
                integration_config_fpath,
                '--no-ssh-host-key-check',
                'run',
                '--no-tty',
                '--',
                'sh',
                '-ec',
                'command -v nginx >/dev/null; test "$APP_TEST_LITERAL" = "$1"; '
                'test "$(cat /data/marker)-$(cat /files/marker)" = preserved-preserved; '
                'cat; exit 7',
                'sh',
                literal,
                capture=True,
                check=False,
                text=False,
                input=payload,
            )
            assert result.returncode == 7, result.stderr
            assert result.stdout == payload
        finally:
            del compose_model['networks']
            compose_fpath.write_text(yaml.safe_dump(compose_model))
            exe_dev.host_ssh(vm_name, 'docker', 'image', 'tag', info['Image'], web['image'])

        network_id = exe_dev.host_ssh(
            vm_name,
            'docker',
            'network',
            'inspect',
            '--format',
            '{{.Id}}',
            network,
            capture=True,
        ).stdout.strip()
        assert network_id == info['NetworkSettings']['Networks'][network]['NetworkID']

        self.check_interactive_task(integration_config_fpath, exe_dev, vm_name)
        one_offs = exe_dev.host_ssh(
            vm_name,
            'docker',
            'ps',
            '-aq',
            '--filter',
            'label=com.docker.compose.project=compose-example',
            '--filter',
            'label=com.docker.compose.oneoff=True',
            capture=True,
        )
        assert not one_offs.stdout.strip()

        run_cli(integration_config_fpath, 'deploy')
        assert (
            exe_dev.host_ssh(
                vm_name,
                'docker',
                'inspect',
                '--format',
                '{{.Id}}',
                container,
                capture=True,
            ).stdout.strip()
            == first_id
        )

        del compose_model['services']['orphan']
        compose_fpath.write_text(yaml.safe_dump(compose_model))
        selected_profile['APP_TEST_VALUE'] = 'updated-value'
        env_fpath.write_text(yaml.safe_dump(env_model))
        run_cli(integration_config_fpath, 'deploy')
        exe_dev.host_ssh(
            vm_name,
            'docker',
            'exec',
            container,
            'sh',
            '-ec',
            'test "$(cat /data/marker)" = preserved; '
            'test "$(cat /files/marker)" = preserved; test "$APP_TEST_VALUE" = updated-value',
        )
        orphans = exe_dev.host_ssh(
            vm_name,
            'docker',
            'ps',
            '-aq',
            '--filter',
            'label=com.docker.compose.project=compose-example',
            '--filter',
            'label=com.docker.compose.service=orphan',
            capture=True,
        )
        assert not orphans.stdout.strip()
        http = exe_dev.host_ssh(vm_name, 'curl', '-fsS', 'http://127.0.0.1:8925/', capture=True)
        assert 'Welcome to nginx!' in http.stdout
        with urlopen(f'https://{vm_name}.exe.xyz/', timeout=10) as response:
            assert b'Welcome to nginx!' in response.read()

        env_fpath.unlink()
        compose_fpath.unlink()
        status = run_cli(integration_config_fpath, 'status')
        assert 'VM reachable: yes' in status
        assert 'Compose project running: yes' in status
