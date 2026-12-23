# lexe

[![nox](https://github.com/level12/lexe/actions/workflows/nox.yaml/badge.svg)](https://github.com/level12/lexe/actions/workflows/nox.yaml)


## SSH

Lexe uses your OpenSSH configuration and agent for direct SSH, `docker pussh`, and
Docker over SSH. Before running unattended, make sure your OpenSSH host-key policy
can accept the VM's key without prompting.

- `-i` / `--ssh-key PATH` adds an identity for exe.dev connections and disables
  agent authentication. OpenSSH can still use identity files from your SSH config.
- `--no-ssh-host-key-check` skips strict host-key checking for the VM and discards
  writes to the user known-hosts file. The `exe.dev` control plane uses your normal
  host-key policy.


## VM updates

`lexe provision` enables daily Ubuntu package updates. When an update requires a
reboot, the VM reboots at 03:30 in its local timezone, even with active SSH sessions.
Package upgrades may also briefly restart services, including Docker, during the
daily update run.


## Deploy modes

Services support three deploy modes via `services.<name>.deploy`:

- `always`: normal app services. They are part of the main deploy group and are
  recreated on each deploy.
- `contingent`: dependency services that should be available for deploy hooks and app
  startup, but are not normally recreated unless `--restart-all` is used.
- `exclusive`: app services that are part of the main deploy group, but should be
  stopped before `start-pre` hooks run.

Use `exclusive` when `start-pre` needs a short maintenance window, especially for
destructive or connection-sensitive database tasks such as dropping and recreating a
database before reseeding it. That lets `lexe` stop the existing service first, run the
pre-start hooks without live app connections, and then start the service again.


## Deploying registry images with Compose

Set `project.deploy-mode: compose` in `lexe.yaml` next to `compose.yaml`. Run
`lexe provision` once to prepare the VM, then run `lexe deploy` to apply the
manifest. Compose defines the services and their lifecycle. See the
[Compose example](examples/compose/lexe.yaml).

Both deployment modes run Docker Compose on your workstation and connect to the VM's
Docker Engine over SSH. In Compose mode, relative bind mounts resolve under
`/srv/lexe/<project-name>` on the VM. Prepare any files a container must bind-mount
on the VM with the permissions the container needs. Use VM paths or relative paths
in place of workstation paths derived from `~`, `$HOME`, or `$PWD`. For private registry
images, sign in to the registry with Docker on your workstation. Set
`deploy.wait-timeout` to change the default 90-second startup wait. In Compose mode,
`public.port` selects the primary exe.dev HTTP proxy port during provisioning.

Use `deploy.env-config` to select a profile, a group, or an ordered list of both.
Lexe resolves the selection locally and makes those values available to Compose
in either deployment mode. Declare the variables under each service's
`environment` to give them to the container. Later selections override earlier ones.
Lexe disables automatic `.env` loading in Compose mode and when env-config is selected
in build mode. In both cases it checks for missing interpolation variables before
starting a deploy. A bare environment entry also needs a value. Use an explicit
empty string if that is intentional. Compose and hook output is captured in these
deployments because it can contain resolved values. Env-config's override rules,
including local config and explicit 1Password overrides, still apply. Keep runtime
controls such as `PATH`, `DOCKER_HOST`, and `SSH_AUTH_SOCK` out of deployment profiles.
The [Flask example](examples/flask/lexe.yaml) uses the same setting in build mode.


## Running one-off commands

Use `lexe run` from the deployment checkout to start a temporary container on the
VM with the selected service's deployed image. Both deploy modes support it.

```sh
lexe run -- python manage.py migrate
lexe run --service worker -- python -m jobs.reconcile --dry-run
lexe run --entrypoint '' -- sh
lexe run --no-tty -- python manage.py dumpdata > backup.json
```

`--service` overrides `run.service` in `lexe.yaml`. The default is `web`.
For projects without `web`, choose a service explicitly or set `run.service`.
Run `lexe exec` for commands on the VM host.

The command uses the deployed service's image, named volumes, and networks. Use the
same Compose files and environment as the deployment. Changes to shared mounts and
databases persist. The command runs attached, passes through its exit code, and
removes the temporary container when it exits. Use `--no-tty` for separate stdout and
stderr streams. Use `--entrypoint PATH` to replace the service entrypoint or
`--entrypoint ''` to run the command directly. When SSH disconnects, check the
container named in the diagnostic before retrying the command.


## Dev


### Copier Template

Project structure and tooling mostly derives from
[Coppy](https://github.com/level12/coppy). See its documentation for context and
additional instructions.

This project can be updated from the upstream repo, see
[Updating a Project](https://github.com/level12/coppy?tab=readme-ov-file#template-updates).


### Project Setup

From zero to hero (passing tests that is):

1. Ensure [host dependencies](https://github.com/level12/coppy/wiki/Mise) are installed

2. Start docker service dependencies (if applicable):

   `docker compose up -d`

3. Sync [project](https://docs.astral.sh/uv/concepts/projects/) virtualenv w/ lock file:

   `uv sync`

4. Configure prek:

   `prek install`

5. Run tests:

   `nox`


### Abra workspaces

With [Abra](https://github.com/rsyring/agent-branch) installed, run
`abra create my-change` from the main checkout. Abra creates a sibling worktree
and runs the `abra-post-create` mise task to sync its Python environment from
`uv.lock`.

Run `abra run-hook my-change post-create` to repeat setup or
`abra teardown my-change` to remove the workspace when you're done.


### SSH integration tests

`pytest -m integration` creates and removes VMs for the Hello, Flask, and Compose
examples. Each checkout gets a suffix for its test VM names and locally built Docker
images, so the suite can run in parallel from different worktrees. A test fails if its
VM name is already in use. If a run was interrupted, check for leftover test VMs
before tearing down the worktree. A rerun reports any existing test VM by name.

Place the dedicated private key at `tests/ssh-keys/id_lexe_exe_dev_tests` and register
its public key with the exe.dev test account. The key directory is gitignored.
Put a trusted `exe.dev` host-key entry in `tests/ssh-keys/known_hosts`, using the
[published exe.dev fingerprints](https://exe.dev/docs/faq/host-key) to verify it.
The suite uses these files with an isolated OpenSSH config. A worktree without its own
`tests/ssh-keys` directory uses the one in the main checkout.


### Versions

Versions are date based. A `version` task shows and bumps versions:

```shell

  # Show current version
  mise run version show

  # Bump version based on date, tag, and push:
  mise run version bump

  # See other options
  mise run version -- --help
```
