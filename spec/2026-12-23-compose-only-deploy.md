# Compose-only deployments

Lexe deploys registry-image projects from a single `compose.yaml`. Both deployment
modes run Docker Compose on the workstation and reach the VM's Docker Engine using
Docker's SSH transport. Each project has a dedicated exe.dev VM and a required
`lexe.yaml`. Provisioning and deploying are separate commands.
[Docker over SSH](https://docs.docker.com/engine/security/protect-access/)


## Configuration

Set `project.deploy-mode: compose` in the project's `lexe.yaml`. Compose defines
services, dependencies, pull policies, health checks, and restart behavior in this
mode. Lexe's service declarations, deploy hooks, and build flags apply to the
default build-and-transfer mode.

Use `deploy.env-config` in either mode to select an env-config profile or group.
For example, an `env-config.yaml` can define these profiles and group.

```yaml
profile:
  site-defaults:
    APP_LOG_LEVEL: info
  site-production:
    APP_API_TOKEN: 'op://Production/Example Site/api-token'
group:
  site-secrets:
    - site-production
```

In `lexe.yaml`, select a single name with a string.

```yaml
project:
  name: example-site
  vm-host: lexe-example-site
  deploy-mode: compose

deploy:
  env-config: site-secrets
```

Use a list to select multiple profiles or groups in order.

```yaml
deploy:
  env-config:
    - site-defaults
    - site-secrets
```

Lexe follows env-config's precedence. Later profiles override earlier values,
including profiles in groups. A profile takes precedence over a same-named group.
Omit the setting when env-config is unnecessary. All resolved variables retain their
original names. Declare the variables under the relevant service's `environment`.
Use strings or booleans for values and quote numbers intended as strings.
For example, a Python web service can use
`APP_API_TOKEN: ${APP_API_TOKEN:?APP_API_TOKEN is required}` in
`compose.server.yaml` and read `os.environ['APP_API_TOKEN']` at runtime.
[Compose interpolation](https://docs.docker.com/reference/compose-file/interpolation/)


## Deployment design

- **Shared Compose runner.** Start from the client-side deployment in `c03ed5f`.
  Both modes use the same local runner, SSH identity and host-key settings, and
  Docker Engine transport. The VM needs Docker Engine. The Compose CLI and project
  files stay on the workstation.
- **Build and transfer.** Build and tag the image locally and upload it with
  `docker pussh`. Keep the existing Compose files, service ordering,
  recreation policy, and hook execution.
- **Compose only.** Read and validate the manifest locally before startup. Require
  an image for each service and reject builds and external manifest or service file
  references. Apply the same manifest and environment used for validation. With
  Compose's health wait, successful startup means services are running or healthy.
  The wait defaults to 90 seconds and can be set with `deploy.wait-timeout`.
  Compose reuses unchanged containers and removes orphan containers while retaining
  named volumes. This mode can run outside a Git worktree.
  Only services active under the manifest's default profile selection are deployed.
  [Compose config](https://docs.docker.com/reference/cli/docker/compose/config/)
  [Compose up](https://docs.docker.com/reference/cli/docker/compose/up/)
- **Files and mounts.** Compose resolves relative bind sources for registry-image
  projects under `/srv/lexe/<project-name>` on the VM. Absolute sources refer to
  VM paths as written. Compose and Docker handle the declared mounts and volumes.
  Use explicit paths in place of workstation home-directory shortcuts. Put any
  bind-mounted files on the VM with the permissions the container requires.
  [Compose project directory](https://docs.docker.com/reference/cli/docker/compose/)
  [Docker bind mounts](https://docs.docker.com/engine/storage/bind-mounts/)
- **Environment.** Load and resolve env-config locally once per deploy using its
  Python API, starting at the directory containing `lexe.yaml`. Reject unknown
  names, invalid values, and reserved launcher, Docker, Compose, and Lexe keys
  before connecting. Pass the resolved values in the local Compose child's
  environment, including for build-mode hooks. Compose sends service configuration
  through the Docker API over SSH. Values stay out of build and transfer commands,
  command arguments, and Lexe diagnostics. Capture potentially sensitive Compose
  output and report the failing operation and exit status. Disable automatic
  `.env` loading in Compose-only mode and when env-config is selected in build
  mode. Docker retains values declared in the container's environment for restarts.
  When Compose output is private, preflight checks catch unset interpolation and
  pass-through variables. Use an explicit empty value when a service needs one.
  Env-config keeps its normal local override rules and explicit environment
  overrides for 1Password references.
  [Compose environment settings](https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_disable_env_file)
- **Provision and status.** Reuse VM creation, Docker readiness, and public proxy
  setup. Build mode also prepares the image store for `docker pussh`. In Compose
  mode, `public.port` sets the primary proxy port before enabling public access.
  Status queries the remote Engine by Compose project label and includes exited
  containers. It works without the manifest or deployment credentials and
  distinguishes query failure from a project with no running containers.
  [Compose project labels](https://docs.docker.com/reference/compose-file/container-spec/#labels)
  [exe.dev HTTP proxies](https://exe.dev/docs/proxy)

Run one deploy at a time per project. A disconnected deploy can leave some services
updated. Check `lexe status` and redeploy to reconcile the project. File uploads,
registry credential setup, concurrent deploy coordination, and rollback are
separate work. OS patching and restic backups are tracked separately.
[Lexe ToDos](todo.md)


## Validation

- [x] Local Compose validated the Mealie reference manifest with dummy values and
  resolved its relative bind under an explicit VM project directory. The example
  uses registry images, a named volume, and a loopback-published port. Mealie has
  never been deployed.
- [x] Tests cover deployment mode and project validation, unsupported files,
  and a failed local Compose preflight that stops before startup.
- [x] Tests cover scalar and ordered-list env-config selection, override
  precedence, unknown names, omitted selections, and safe diagnostics. A test with
  the installed Compose CLI checks empty and multiline values and a relative bind
  path. The deploy tests verify that validation and startup share their inputs.
- [x] Existing build-mode deploy tests pass, including local build and transfer,
  service ordering, and hooks.
- [x] The exe.dev integration suite passed on disposable VMs. It covers the Flask
  application's and hooks' env-config values and the Compose project's deploy and
  redeploy behavior, including HTTP proxy access, status, literal values,
  unchanged container reuse, volume persistence, and orphan removal.
