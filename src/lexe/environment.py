from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import re

import click
from env_config.config import load
from env_config.core import EnvConfig

from lexe.config import LexeConfig


RESERVED_NAMES = {'PATH', 'HOME', 'ENV', 'BASH_ENV', 'TMPDIR'}
RESERVED_PREFIXES = ('COMPOSE_', 'DOCKER_', 'DYLD_', 'LD_', 'LEXE_', 'PYTHON', 'SSH_', 'XDG_')


def resolve_environment(config: LexeConfig) -> dict[str, str]:
    names = list(config.deploy.env_config)
    if not names:
        return {}

    try:
        resolver = EnvConfig(load(config.project.path.absolute()))
        unknown = set(names) - resolver.known_names()
        if unknown:
            raise click.ClickException(
                f'Unknown env-config profiles or groups: {", ".join(sorted(unknown))}',
            )
        entries = resolver.select_in_order(names)
    except click.ClickException:
        raise
    except Exception:
        raise click.ClickException('Could not load the selected env-config profiles.') from None

    resolved = {}
    for name, value in entries.items():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', name)
            or name in RESERVED_NAMES
            or name.startswith(RESERVED_PREFIXES)
        ):
            raise click.ClickException('env-config selected an invalid or reserved variable name.')
        if not isinstance(value, (str, bool)):
            raise click.ClickException(f'env-config value for {name} must be a string or boolean.')
        try:
            # Resolver subprocess failures can print their captured output.
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                resolved_value = resolver.resolve_value(name, value)
        except Exception:
            raise click.ClickException(f'Could not resolve env-config value for {name}.') from None
        if not isinstance(resolved_value, str) or '\0' in resolved_value:
            raise click.ClickException(f'env-config value for {name} is invalid.')
        resolved[name] = resolved_value
    return resolved
