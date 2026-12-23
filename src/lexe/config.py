from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
import yaml

from .exc import ConfigError


def find_upwards(d: Path, filename: str) -> Path | None:
    root = Path(d.root)

    while d != root:
        attempt = d / filename
        if attempt.exists():
            return attempt
        d = d.parent

    return None


def find_lexe_fpath(start_at: Path) -> Path:
    if start_at.is_dir():
        config_fpath = find_upwards(start_at, 'lexe.yaml')

        if config_fpath is None:
            raise ValueError(f'No lexe.yaml in {start_at} or parents')

    elif start_at.suffix == '.yaml':
        config_fpath = start_at

    else:
        raise ValueError(f'{start_at} should be a directory or .yaml file')

    return config_fpath


HookCommand = str | list[str]
DeployMode = Literal['always', 'contingent', 'exclusive']


def _normalize_hook_commands(value: object) -> list[HookCommand]:
    if value is None:
        return []

    if isinstance(value, str):
        return [value]

    if not isinstance(value, list):
        raise ValueError('hook commands must be a string, list[str], or list[list[str]]')

    if all(isinstance(item, str) for item in value):
        return value

    if all(isinstance(item, list) and all(isinstance(arg, str) for arg in item) for item in value):
        return value

    raise ValueError('hook commands must be a string, list[str], or list[list[str]]')


class LexeBaseModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class ProjectConfig(LexeBaseModel):
    path: Path
    name: str
    vm_host: str = Field(alias='vm-host')
    deploy_mode: Literal['build', 'compose'] = Field(default='build', alias='deploy-mode')

    @model_validator(mode='after')
    def validate_compose_identity(self) -> Self:
        if self.deploy_mode == 'compose':
            if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', self.name):
                raise ValueError('Compose project name must be lowercase letters, digits, - or _')
            if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', self.vm_host):
                raise ValueError('vm-host must be a valid exe.dev VM name')
        return self


class PublicConfig(LexeBaseModel):
    port: int | None = Field(default=None, ge=1, le=65535)
    healthcheck_url: str | None = Field(default=None, alias='healthcheck-url')


class ServiceHooksConfig(LexeBaseModel):
    start_pre: list[HookCommand] = Field(default_factory=list, alias='start-pre')
    start_post: list[HookCommand] = Field(default_factory=list, alias='start-post')

    @field_validator('start_pre', 'start_post', mode='before')
    @classmethod
    def normalize_hook_commands(cls, value: object) -> list[HookCommand]:
        return _normalize_hook_commands(value)


class ServiceConfig(LexeBaseModel):
    deploy: DeployMode = 'always'
    hooks: ServiceHooksConfig = Field(default_factory=ServiceHooksConfig)

    @model_validator(mode='before')
    @classmethod
    def none_to_empty_dict(cls, value: object) -> object:
        if value is None:
            return {}

        return value


class DeployHooksConfig(LexeBaseModel):
    deploy_pre: list[HookCommand] = Field(default_factory=list, alias='deploy-pre')
    deploy_post: list[HookCommand] = Field(default_factory=list, alias='deploy-post')

    @field_validator('deploy_pre', 'deploy_post', mode='before')
    @classmethod
    def normalize_hook_commands(cls, value: object) -> list[HookCommand]:
        return _normalize_hook_commands(value)


class DeploymentConfig(LexeBaseModel):
    model_config = ConfigDict(extra='forbid')

    env_config: tuple[str, ...] = Field(default=(), alias='env-config')
    wait_timeout: int = Field(default=90, alias='wait-timeout', gt=0)

    @field_validator('env_config', mode='before')
    @classmethod
    def normalize_env_config(cls, value: object) -> object:
        if isinstance(value, str):
            value = (value,)
        if not isinstance(value, (list, tuple)) or any(
            not isinstance(name, str) or not name.strip() for name in value
        ):
            raise ValueError('env-config must be a profile or group name, or a list of names')
        return value


class RunConfig(LexeBaseModel):
    model_config = ConfigDict(extra='forbid')

    service: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_.-]+$')


class LexeConfig(LexeBaseModel):
    project: ProjectConfig
    public: PublicConfig | None = None
    services: dict[str, ServiceConfig]
    hooks: DeployHooksConfig = Field(default_factory=DeployHooksConfig)
    deploy: DeploymentConfig = Field(default_factory=DeploymentConfig)
    run: RunConfig = Field(default_factory=RunConfig)

    @model_validator(mode='before')
    @classmethod
    def configure_deploy_mode(cls, value: object) -> object:
        if not isinstance(value, dict) or not isinstance(value.get('project'), dict):
            return value
        if value['project'].get('deploy-mode') == 'compose':
            if 'services' in value or 'hooks' in value:
                raise ValueError('Compose mode takes its services and hooks from compose.yaml')
            unexpected = set(value) - cls.model_fields.keys()
            for section, model in (('project', ProjectConfig), ('public', PublicConfig)):
                fields = value.get(section)
                if isinstance(fields, dict):
                    keys = {field.alias or name for name, field in model.model_fields.items()}
                    unexpected.update(f'{section}.{key}' for key in fields.keys() - keys)
            if unexpected:
                names = ', '.join(sorted(map(str, unexpected)))
                raise ValueError(f'Unknown Compose configuration keys: {names}')
            return value | {'services': {}}
        return value

    @field_validator('services')
    @classmethod
    def require_build_services(
        cls,
        services: dict[str, ServiceConfig],
        info: ValidationInfo,
    ) -> dict[str, ServiceConfig]:
        project = info.data.get('project')
        if project and project.deploy_mode == 'build' and not services:
            raise ValueError('at least one service is required')
        return services

    @classmethod
    def from_yaml(cls, yaml_fpath: Path) -> Self:
        config = yaml.safe_load(yaml_fpath.read_text()) or {}
        if not isinstance(config, dict):
            raise ValueError('lexe.yaml format is invalid, check docs for example config')

        if isinstance(config.get('project'), dict):
            config['project']['path'] = yaml_fpath.parent

        try:
            return cls.model_validate(config)
        except ValidationError as e:
            raise ConfigError(e.errors()) from e

    @classmethod
    def find_lexe(cls, start_at: Path) -> Self:
        return cls.from_yaml(find_lexe_fpath(start_at))


class CLIOpts(LexeBaseModel):
    ssh_ident_fpath: Path | None = None
    no_ssh_host_key_check: bool = False

    @field_validator('ssh_ident_fpath')
    @classmethod
    def absolute_ssh_key(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        return value.expanduser().absolute()


@dataclass(frozen=True)
class ConfigOpts:
    config: LexeConfig
    opts: CLIOpts
