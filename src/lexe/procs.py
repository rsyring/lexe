from collections.abc import Iterable
from contextlib import contextmanager
import logging
from os import defpath, environ
from pathlib import Path
from shlex import join, quote
from shutil import which
import subprocess
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory

from lexe.config import CLIOpts


log = logging.getLogger(__name__)


class CalledProcessError(subprocess.CalledProcessError):
    @classmethod
    def from_cpe(cls, exc: subprocess.CalledProcessError):
        return cls(
            returncode=exc.returncode,
            cmd=exc.cmd,
            output=exc.output,
            stderr=exc.stderr,
        )

    def __str__(self):
        return super().__str__() + f'\nSTDOUT: {self.stdout}' + f'\nSTDERR: {self.stderr}'


def sub_run(
    *args,
    capture=False,
    returns: Iterable[int] | None = None,
    log_command: bool = True,
    **kwargs,
) -> CompletedProcess:
    kwargs.setdefault('check', not bool(returns))
    capture = kwargs.setdefault('capture_output', capture)
    args = (*args, *kwargs.pop('args', ()))
    env = kwargs.pop('env', None)
    if env:
        kwargs['env'] = environ | env
    if capture or 'input' in kwargs:
        kwargs.setdefault('text', True)

    try:
        if log_command:
            log.debug(f'Running: {" ".join(str(a) for a in args)}')
        result = subprocess.run(args, **kwargs)
        if returns and result.returncode not in returns:
            raise subprocess.CalledProcessError(result.returncode, args[0])
        return result
    except subprocess.CalledProcessError as e:
        if capture:
            raise CalledProcessError.from_cpe(e) from e
        raise
    except Exception as e:
        raise CalledProcessError('n/a', args, '', '') from e


def exe_dev_ssh_args(
    destination: str,
    opts: CLIOpts | None,
) -> tuple[str | Path, ...]:
    host = destination.rsplit('@', 1)[-1]
    is_vm = host.endswith('.exe.xyz')
    if opts is None or (not is_vm and host != 'exe.dev'):
        return ()

    args: tuple[str | Path, ...] = ()
    if is_vm and opts.no_ssh_host_key_check:
        args = ('-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null')
    if opts.ssh_ident_fpath is not None:
        args = (
            *args,
            '-o',
            'IdentitiesOnly=yes',
            '-o',
            'IdentityAgent=none',
            '-i',
            opts.ssh_ident_fpath,
        )
    return args


@contextmanager
def docker_host_url(remote_host: str, opts: CLIOpts | None = None):
    yield f'ssh://{remote_host}'


@contextmanager
def docker_client_env(remote_host: str, opts: CLIOpts | None = None):
    ssh_args = exe_dev_ssh_args(remote_host, opts)
    if not ssh_args:
        yield {}
        return

    ssh_bin = which('ssh')
    if ssh_bin is None:
        raise FileNotFoundError('ssh executable not found on PATH')
    executable = quote(str(Path(ssh_bin).absolute()))
    overrides = join(str(arg) for arg in ssh_args)
    host = quote(remote_host)

    with TemporaryDirectory(prefix='lexe-docker-ssh-') as tmp_dir_name:
        wrapper_fpath = Path(tmp_dir_name) / 'ssh'
        # Inspect the destination in Docker's and pussh's SSH calls. Unknown options and
        # unrelated destinations pass through so nested SSH commands keep their own policy.
        wrapper_fpath.write_text(
            '#!/bin/sh\n'
            'is_target() {\n'
            '    while [ "$#" -gt 0 ]; do\n'
            '        case "$1" in\n'
            '            --) shift; break ;;\n'
            '            -[FilLopO]) shift; [ "$#" -gt 0 ] || return 1 ;;\n'
            '            -[FilLopO]?*|-f|-N|-T) ;;\n'
            '            -*) return 1 ;;\n'
            '            *) break ;;\n'
            '        esac\n'
            '        shift\n'
            '    done\n'
            f'    [ "$#" -gt 0 ] && [ "${{1##*@}}" = {host} ]\n'
            '}\n'
            'if is_target "$@"; then\n'
            f'    exec {executable} {overrides} "$@"\n'
            'fi\n'
            f'exec {executable} "$@"\n',
        )
        wrapper_fpath.chmod(0o700)
        yield {'PATH': f'{tmp_dir_name}:{environ.get("PATH", defpath)}'}


def ssh(
    destination: str,
    *command: str | Path,
    opts: CLIOpts | None = None,
    tty: bool = False,
    **kwargs,
):
    args: tuple[str | Path, ...] = (destination,)
    if command:
        args = (destination, join(str(arg) for arg in command))

    args = (*exe_dev_ssh_args(destination, opts), *args)

    if tty:
        args = ('-t', *args)

    return sub_run('ssh', args=args, **kwargs)
