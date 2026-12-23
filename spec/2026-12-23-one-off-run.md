# Run one-off commands on the VM

Status: Implemented and validated on both example deploy modes.

Add `lexe run` for migrations, application consoles, and maintenance scripts. Each
invocation starts a fresh container on the project's VM using the selected Compose
service's deployed image. `lexe exec` continues to run commands on the VM host.


## Command and service selection

```sh
lexe run -- python manage.py migrate
lexe run --service worker -- python -m jobs.reconcile --dry-run
lexe run -- sh
lexe run --no-tty -- python manage.py dumpdata > backup.json
```

Select the service in this order: `--service NAME`, `run.service` in `lexe.yaml`,
then `web`. For example, a worker-only project can set `run.service` to `worker`.
Use Compose service keys and report the available deployed services if the target
is missing. Require an explicit choice for projects without `web` or a configured
default, even if only one service is deployed. This keeps a database or sidecar from
becoming the implicit target.

Place Lexe's command options before the executable. Accept `--` as an explicit
separator and pass the command and its arguments unchanged. Replace the service's
default command and keep its entrypoint. `--entrypoint PATH` overrides the entrypoint
when needed, and `--entrypoint ''` clears it. Invoke a shell explicitly for shell
syntax such as `sh -c 'cmd1 | cmd2'`.


## Image and configuration

- **Resolve the deployed image on the VM.** Find normal service containers by
  Compose project and service labels. Running and stopped containers both qualify.
  Replicas must agree on the image ID. Fail before launch if the service has never
  been deployed, its image is missing, or the containers disagree. Pin the immutable
  image ID so a retagged registry image or a newer local checkout cannot change the
  code that runs. Build mode uses the deployed build-image reference for
  `LEXE_IMAGE` interpolation when needed. If that reference is ambiguous, fail with
  instructions to reconcile the deployment.
- **Use the project's Compose inputs.** Run Compose on the workstation against the
  VM's Docker Engine using Lexe's existing SSH settings. Reuse the deployment file
  selection, project identity, path resolution, and env-config handling in both
  deploy modes. Use the checkout and deployment environment that produced the
  deployed service. Check the resolved service environment against its deployed
  environment before launch, excluding Docker-generated values. Report any drift
  with service context and keep values private. The VM's container metadata supplies
  the image and the matching inputs supply the service model. Deployed proxy values
  carry over to the task. For unset proxy variables, Compose can still apply the
  current Docker client's defaults. This preserves Docker's default behavior
  without adding blank proxy variables to each task.
- **Reuse existing resources.** The task runs with the service's user, working
  directory, networks, named volumes, and VM bind mounts. Treat named networks and
  volumes as external in the launch model so Compose only looks them up. Require
  existing bind sources and check the attachments against the deployed service.
  Give the task its own container name, network identity, and writable layer. Shared
  mounts and external systems retain writes made by the command. Anonymous volumes
  are task-local. Services that join the host network or another container's
  namespaces require a regular service container.
  [Compose networks](https://docs.docker.com/reference/compose-file/networks/#external),
  [Compose volumes](https://docs.docker.com/reference/compose-file/volumes/#external)
- **Limit the launch to one container.** Use Compose's foreground one-off behavior
  with automatic removal and the equivalents of `--no-deps` and `--pull never`.
  The task uses its own name for DNS and publishes zero host ports. Disable Compose
  service lifecycle hooks and health checks in the launch model. Invoke only the
  requested command with the service entrypoint. Dependencies must already be
  available if the command needs them. `lexe status` should count regular service
  containers only when reporting whether the project is running.


## Terminal and failure behavior

- Attach stdin and stream stdout and stderr. Allocate a TTY when stdin and stdout
  are terminals. `--no-tty` keeps stdin open for pipelines and preserves separate,
  byte-for-byte output streams. Put Lexe's progress and diagnostics on stderr.
  Keep rendered configuration and secret-bearing preflight output private. Command
  output is streamed verbatim.
- Return the task's exit code to the caller. Diagnose config, SSH, and launch
  failures with the project and service when known. In Compose-only mode, use a
  manifest input separate from stdin so the task can read a terminal or pipe.
- Forward Ctrl+C to the task and remove the container when it exits, including on
  a nonzero exit. Report its generated name on stderr so operators can inspect or
  stop it if the connection drops. A disconnect can leave the result unknown and
  the task running. Operators should check that task before retrying. Use a stable
  deployment for the duration of the run.


## Precedents

- Heroku uses an attached, disposable dyno for tasks such as migrations and
  consoles. Dokku uses the image from the current deployment and removes the task
  container after exit. Those are the defaults for Lexe.
  [Heroku one-off dynos](https://devcenter.heroku.com/articles/one-off-dynos),
  [Dokku one-off tasks](https://dokku.com/docs/processes/one-off-tasks/)
- Kamal also opens an interactive shell in a new app container by default and makes
  reuse of a live container explicit. Docker Compose supplies the service-based
  behavior Lexe needs, including command overrides, existing network and volume
  references, and opt-in host port publishing.
  [Kamal commands](https://kamal-deploy.org/docs/commands/running-commands-on-servers/#run-interactive-commands-over-ssh),
  [Compose run](https://docs.docker.com/reference/cli/docker/compose/run/)


## Validation

- [x] Compose v5.8.0 parsed a sample launch model with a pinned image ID, external
  network and volume names, and a relative bind resolved under the VM project path.
- [x] Cover target precedence, a missing `web`, service discovery, mixed image IDs,
  config drift, and literal argument forwarding.
- [x] The Flask and Compose example VMs exercised both deploy modes. The tasks
  received their deployed environments and reached Redis, a shared volume, and
  a VM bind mount. The Compose test moved the image tag before launch and verified
  that the task still used the deployed image and that the service container kept
  its ID.
- [x] The Compose example read binary input from a pipe and streamed identical
  bytes to stdout without a TTY. The interactive task read input from a terminal
  and returned 130 on Ctrl+C. The VM had zero one-off containers after both tasks.
- [x] Status reported the project stopped while only a one-off was running.
  Changing driver options in the local manifest left the deployed network ID intact.
