from pathlib import Path

import click

from lexe.config import CLIOpts, ConfigOpts, LexeConfig
from lexe.deploy import Deploy
from lexe.exc import ConfigError
from lexe.provision import Destroy, Provision
from lexe.remote import Exec
from lexe.run import Run
from lexe.status import Status


pass_config_opts = click.make_pass_decorator(ConfigOpts)


@click.group(context_settings={'auto_envvar_prefix': 'lexe'})
@click.option(
    '--config-fpath',
    type=click.Path(path_type=Path),
    default=Path('lexe.yaml'),
    show_envvar=True,
)
@click.option(
    '-i',
    '--ssh-key',
    type=click.Path(path_type=Path, dir_okay=False, exists=True),
    help='Add an identity file for exe.dev SSH connections and disable agent authentication.',
)
@click.option(
    '--no-ssh-host-key-check',
    is_flag=True,
    help='Skip strict SSH host-key checking for the VM. Defaults to OpenSSH policy.',
)
@click.pass_context
def main(
    ctx: click.Context,
    config_fpath: Path,
    ssh_key: Path | None,
    no_ssh_host_key_check: bool,
) -> None:
    try:
        config = LexeConfig.find_lexe(config_fpath)
    except ConfigError as exc:
        raise click.ClickException('\n'.join(exc.errors())) from None
    ctx.obj = ConfigOpts(
        config=config,
        opts=CLIOpts(
            ssh_ident_fpath=ssh_key,
            no_ssh_host_key_check=no_ssh_host_key_check,
        ),
    )


@main.command()
@pass_config_opts
def provision(config_opts: ConfigOpts) -> None:
    Provision(config_opts).run()


@main.command()
@pass_config_opts
def destroy(config_opts: ConfigOpts) -> None:
    Destroy(config_opts).run()


@main.command()
@click.option('--allow-dirty', is_flag=True)
@click.option('--restart-all', is_flag=True)
@pass_config_opts
def deploy(config_opts: ConfigOpts, allow_dirty: bool, restart_all: bool) -> None:
    Deploy(config_opts, allow_dirty=allow_dirty, restart_all=restart_all).run()


@main.command()
@pass_config_opts
def status(config_opts: ConfigOpts) -> None:
    Status(config_opts).run()


@main.command(context_settings={'allow_interspersed_args': False})
@click.option('--service', help='Compose service. Defaults to run.service or web.')
@click.option(
    '--entrypoint',
    help='Override the service entrypoint. Pass an empty string to clear it.',
)
@click.option('-T', '--no-tty', is_flag=True, help='Disable pseudo-terminal allocation.')
@click.argument('command', nargs=-1, type=click.UNPROCESSED, required=True)
@pass_config_opts
def run(
    config_opts: ConfigOpts,
    service: str | None,
    entrypoint: str | None,
    no_tty: bool,
    command: tuple[str, ...],
) -> None:
    """Run a command in a new container on the VM."""
    exit_code = Run(
        config_opts,
        command,
        service=service,
        entrypoint=entrypoint,
        no_tty=no_tty,
    ).run()
    click.get_current_context().exit(exit_code)


@main.command('exec', context_settings={'ignore_unknown_options': True})
@click.option('--tty', is_flag=True)
@click.argument('command', nargs=-1, type=click.UNPROCESSED, required=True)
@pass_config_opts
def exec_(config_opts: ConfigOpts, tty: bool, command: tuple[str, ...]) -> None:
    Exec(config_opts, command=tuple(command), tty=tty).run()
