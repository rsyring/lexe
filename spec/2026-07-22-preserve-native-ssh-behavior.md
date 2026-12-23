# Preserve native SSH behavior

Date: 2026-07-22
Status: Implemented and validated

Lexe currently forces `StrictHostKeyChecking=accept-new` by default. For Docker
operations it also supplies a temporary SSH config that bypasses the developer's
OpenSSH config. This can break deployments that rely on a configured agent such as
1Password.


## Behavior

- By default, direct SSH, `docker pussh`, and Docker over SSH use the caller's
  environment and OpenSSH's normal config discovery. Lexe supplies no SSH wrapper,
  identity options, or host-key policy. Docker and its plugins can still supply their
  own transport options. Document that unattended first connections need a trust
  policy that can accept the VM's host key without prompting.
- `-i` / `--ssh-key <path>` adds the specified identity for exe.dev connections
  and sets `IdentitiesOnly=yes` and `IdentityAgent=none`. Resolve relative paths
  against the caller's working directory before invoking any transport. OpenSSH can
  still try other configured identity files or reuse a multiplexed connection.
- `--no-ssh-host-key-check` lets VM connections accept untrusted host keys without
  writing to the user's `known_hosts`. Omit the flag to inherit OpenSSH's policy.
  Connections to the `exe.dev` control plane retain their host-key policy.
- Remove `--ssh-host-key-check`, both forms of `--ssh-known-hosts-manage`, and the
  legacy `LEXE_USE_EXE_DEV_TEST_KEY` setting. Update CLI help and affected usage.
- Apply one set of explicit overrides across all three transports. Scope any Docker
  SSH wrapper to the intended VM and preserve normal config discovery. Pass through
  SSH calls with unrecognized options so their destination keeps its native policy.


## Integration tests

- Put a test-only `ssh` wrapper on the suite's `PATH` to load an isolated config
  across all three transports. Authenticate solely with the dedicated key at
  `tests/ssh-keys/id_lexe_exe_dev_tests` in the gitignored repo directory. Isolate
  the test process from the developer's agent and control sockets. Fail early if
  the key is missing.
- Require strict host-key checking for `exe.dev`, including provisioning, sharing,
  and cleanup. Use a test-only `known_hosts` file with a trusted `exe.dev` key before
  the first control-plane call. Verify the key using the
  [published exe.dev host-key fingerprints](https://exe.dev/docs/faq/host-key).
  Keep all test host-key storage isolated from the developer's files.
- Create fresh VMs for apps under `examples/` and fail on a name collision. Deploy to
  and clean up only VMs created by the current run. Exercise Lexe's host-key opt-out
  on those VMs.


## Validation

- Check that native mode adds no SSH options or wrapper. Verify that explicit
  overrides take effect across all three transports and stay scoped to the intended
  destinations. Cover relative key paths and inherited host-key policy.
- Run the unit suite and opt-in integration suite. The live suite exercises direct
  SSH during provisioning, `docker pussh` during deploy, and Docker over SSH during
  deploy and status.
- On a fresh example VM, manually check native deploy and status using OpenSSH's
  configured `IdentityAgent`, such as 1Password, with `SSH_AUTH_SOCK` unset and no
  Lexe SSH flags.
- **Offline:** All 60 unit tests passed. The installed Docker CLI and `docker pussh`
  0.4.2 both ran the wrapper and received the explicit SSH options.
- **Live:** Both example integration tests passed and removed the VMs they created.
  The suite read the dedicated key from `tests/ssh-keys/` and verified the `exe.dev`
  control-plane host key.
- **Native agent:** On a fresh Hello VM, provision, deploy, status, and exec passed
  with a temporary `ssh-agent` selected through `IdentityAgent`, with `SSH_AUTH_SOCK`
  unset and no Lexe SSH flags. Cleanup removed the VM.
