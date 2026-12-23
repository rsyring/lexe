from hashlib import blake2s
from pathlib import Path
from socket import gethostname
from urllib.request import urlopen

from click.testing import CliRunner
import pytest
import yaml

from lexe.cli import main
from lexe.config import ConfigOpts, LexeConfig
from lexe.deploy import Deploy
from lexe.provision import Destroy, ExeDev, Provision


REPO_DPATH = Path(__file__).resolve().parents[2]
HELLO_APP_DPATH = REPO_DPATH / 'examples' / 'hello'
FLASK_APP_DPATH = REPO_DPATH / 'examples' / 'flask'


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

    @pytest.mark.parametrize('app_dpath', (HELLO_APP_DPATH, FLASK_APP_DPATH))
    def test_worktree_names(self, app_dpath, integration_config):
        original = LexeConfig.find_lexe(app_dpath)
        project = integration_config.project
        suffix = worktree_suffix(REPO_DPATH)
        assert project.path == original.project.path
        assert project.vm_host == f'{original.project.vm_host}-{suffix}'
        assert project.name == f'{original.project.name}-{suffix}'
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
        assert 'pre-start' in response
        assert 'app.py startup' in response
        assert 'post-start' in response
        assert (
            response.index('pre-start')
            < response.index('app.py startup')
            < response.index('post-start')
        )

        status = run_cli(integration_config_fpath, 'status')
        assert 'VM reachable: yes' in status
        assert 'Compose project running: yes' in status
        assert 'Healthcheck: healthy (200)' in status
