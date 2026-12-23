from collections.abc import Iterator
from os import defpath, environ
from pathlib import Path
from shlex import join
from shutil import which
from unittest.mock import patch

import pytest

from lexe.config import CLIOpts
from lexe.procs import sub_run


@pytest.fixture
def integration_cli_opts(tmp_path) -> Iterator[CLIOpts]:
    repo_dpath = Path(__file__).resolve().parents[2]
    ssh_keys_dpath = repo_dpath / 'tests' / 'ssh-keys'
    if not ssh_keys_dpath.exists():
        worktrees = sub_run(
            'git',
            'worktree',
            'list',
            '--porcelain',
            '-z',
            cwd=repo_dpath,
            capture=True,
        ).stdout
        main_worktree = worktrees.split('\0', 1)[0].removeprefix('worktree ')
        ssh_keys_dpath = Path(main_worktree) / 'tests' / 'ssh-keys'

    ssh_key_fpath = ssh_keys_dpath / 'id_lexe_exe_dev_tests'
    if not ssh_key_fpath.is_file():
        pytest.fail(f'Missing dedicated exe.dev test SSH key: {ssh_key_fpath}')

    known_hosts_fpath = ssh_keys_dpath / 'known_hosts'
    if (
        not known_hosts_fpath.is_file()
        or sub_run(
            'ssh-keygen',
            '-F',
            'exe.dev',
            '-f',
            known_hosts_fpath,
            capture=True,
            check=False,
        ).returncode
    ):
        pytest.fail(f'Add a verified exe.dev host key to {known_hosts_fpath} before testing.')

    ssh_bin = which('ssh')
    if ssh_bin is None:
        pytest.fail('ssh executable not found on PATH')

    config_fpath = tmp_path / 'config'
    config_fpath.write_text(
        'Host exe.dev *.exe.xyz\n'
        '  BatchMode yes\n'
        '  ControlPath none\n'
        '  GlobalKnownHostsFile /dev/null\n'
        '  IdentitiesOnly yes\n'
        '  IdentityAgent none\n'
        '  IdentityFile ${LEXE_TEST_SSH_KEY}\n'
        '  StrictHostKeyChecking yes\n'
        '  UpdateHostKeys no\n'
        '  UserKnownHostsFile ${LEXE_TEST_KNOWN_HOSTS}\n',
    )
    ssh_command = join((str(Path(ssh_bin).absolute()), '-F', str(config_fpath)))
    wrapper_fpath = tmp_path / 'ssh'
    wrapper_fpath.write_text(f'#!/bin/sh\nexec {ssh_command} "$@"\n')
    wrapper_fpath.chmod(0o700)

    env = {
        'PATH': f'{tmp_path}:{environ.get("PATH", defpath)}',
        'LEXE_TEST_SSH_KEY': str(ssh_key_fpath),
        'LEXE_TEST_KNOWN_HOSTS': str(known_hosts_fpath),
    }
    with patch.dict(environ, env):
        yield CLIOpts(no_ssh_host_key_check=True)
