from pathlib import Path
from urllib.request import urlopen

from click.testing import CliRunner
import pytest

from lexe.cli import main
from lexe.config import ConfigOpts, LexeConfig
from lexe.deploy import Deploy
from lexe.provision import Destroy, ExeDev, Provision


HELLO_APP_DPATH = Path(__file__).resolve().parents[2] / 'examples' / 'hello'
FLASK_APP_DPATH = Path(__file__).resolve().parents[2] / 'examples' / 'flask'


@pytest.fixture
def provisioned_app(app_dpath, integration_cli_opts):
    config = LexeConfig.find_lexe(app_dpath)
    config_opts = ConfigOpts(config=config, opts=integration_cli_opts)
    exe_dev = ExeDev(opts=integration_cli_opts)
    vm_name = config.project.vm_host
    if vm_name in exe_dev.list_vms():
        pytest.fail(f'Integration tests require a fresh VM. {vm_name!r} already exists.')
    # Only register cleanup after an explicit create succeeds. Provision can reuse a VM.
    exe_dev.create_vm(vm_name)
    try:
        Provision(config_opts, exe_dev=exe_dev).run()
        yield config_opts
    finally:
        Destroy(config_opts, exe_dev=exe_dev).run()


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

    def test_deploy(self, provisioned_app):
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

        result = CliRunner().invoke(
            main,
            [
                '--config-fpath',
                str(FLASK_APP_DPATH / 'lexe.yaml'),
                '--no-ssh-host-key-check',
                'status',
            ],
            env={'LEXE_SSH_KEY': None, 'LEXE_NO_SSH_HOST_KEY_CHECK': None},
        )

        assert result.exit_code == 0
        assert 'VM reachable: yes' in result.output
        assert 'Compose project running: yes' in result.output
        assert 'Healthcheck: healthy (200)' in result.output
