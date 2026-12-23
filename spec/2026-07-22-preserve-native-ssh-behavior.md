# Preserve native SSH behavior

Date: 2026-07-22
Status: Proposed


## Summary

Lexe should inherit the developer's normal OpenSSH behavior by default. If `ssh exe.dev`
and `ssh <vm>.exe.xyz` work in the developer's shell, Lexe should use the same config
files, agent, keys, host-key policy, proxy settings, and other SSH behavior.

Lexe should only alter SSH behavior when the caller explicitly requests an override.
Integration tests will use those overrides to select the dedicated test key, disable other
identities and agents, and avoid writing ephemeral VM host keys to the developer's
`known_hosts` file. The same override model must apply to direct SSH commands,
`docker pussh`, and Docker clients using `DOCKER_HOST=ssh://...`.


## Context

The SSH refactor in commit `2551298f` was driven mainly by a reasonable goal: replace
environment-variable-based integration-test behavior with explicit options and apply those
options consistently across provision, deploy, and status operations.

The implementation went too far for Docker-based operations. `docker_client_env()`
currently puts an `ssh` wrapper first in `PATH`, and that wrapper executes OpenSSH with
`-F <temporary-config>`. OpenSSH consequently does not read the developer's normal user
config. Settings such as a 1Password `IdentityAgent`, host aliases, `ProxyJump`, and
custom identity selection disappear from Docker's SSH path even though direct SSH works.

The current default `StrictHostKeyChecking=accept-new` override has a related problem: it
changes what a developer would experience with direct SSH even when they did not ask Lexe
to define a host-key policy. The prior SSH spec described this as secure default behavior,
but it conflicts with the stronger invariant established here: normal Lexe usage should
behave like normal SSH.


## Goals

- Preserve the developer's complete OpenSSH behavior when no Lexe SSH override is
  supplied.
- Provide explicit, easy-to-use SSH overrides for integration tests and advanced callers.
- Apply one effective SSH policy consistently to direct SSH, `docker pussh`, and Docker
  over SSH.
- Ensure the integration tests use only the dedicated exe.dev test key and never depend on
  a developer's 1Password agent or personal key.
- Avoid `known_hosts` churn for short-lived integration-test VMs.
- Keep host-key checking under the developer's normal SSH policy unless explicitly
  overridden.


## Non-goals

- Lexe will not parse, reproduce, or merge the contents of OpenSSH config files.
- Lexe will not discover or configure a developer's SSH agent.
- Lexe will not create a second SSH configuration system in `lexe.yaml`.
- Lexe will not automatically repair an invalid developer SSH configuration.


## Design principles


### Native behavior is the default

With no explicit SSH options, Lexe must add no identity, agent, host-key, or `known_hosts`
options. It must invoke `ssh` from the normal environment and allow OpenSSH to read its
standard system and user configuration files.

This means the effective default is "inherit," not `StrictHostKeyChecking=accept-new`.
Security behavior remains whatever the developer gets from invoking OpenSSH directly.


### Explicit overrides are narrow and authoritative

An explicit override changes only the requested part of SSH behavior. The initial
supported overrides should be:

- An identity file. This adds `IdentitiesOnly=yes`, `IdentityAgent=none`, and `-i <path>`
  so the selected identity is deterministic and does not fall back to personal agent keys.
- Disabled host-key checking. This adds `StrictHostKeyChecking=no` and
  `UserKnownHostsFile=/dev/null`.

All other SSH settings continue to come from the normal OpenSSH configuration. In
particular, an explicit identity does not suppress unrelated settings such as `ProxyJump`,
`Port`, `User`, `ConnectTimeout`, or algorithm configuration.


### One policy, multiple adapters

Represent the effective overrides once in `CLIOpts` (or a dedicated SSH options value
owned by it), then derive the following from that value:

- OpenSSH command-line arguments for direct `ssh` calls.
- An optional `ssh` executable wrapper for programs that invoke SSH themselves.
- `docker pussh` arguments and environment variables required by that plugin.

These adapters may differ because the consumers have different interfaces, but they must
express the same effective policy.


## CLI semantics

Omitting all SSH options must select native/inherited behavior.

`--ssh-key <path>` remains an explicit identity override. It must apply to direct SSH and
every Docker SSH path. Selecting a key also selects `IdentitiesOnly=yes` and
`IdentityAgent=none`.

Host-key behavior needs an inherited state in addition to enabled and disabled. The
internal model should therefore be tri-state:

- `None`: inherit OpenSSH configuration; this is the default.
- `True`: explicitly require host-key checking, if this state is retained for CLI
  compatibility.
- `False`: disable host-key checking and use `/dev/null` for `UserKnownHostsFile`.

The preferred public interface is a single `--no-ssh-host-key-check` opt-out whose absence
means inherit. If the current `--ssh-host-key-check/--no-ssh-host-key-check` pair is
retained, Click must use a `None` default so merely omitting it does not create an
override.

`--ssh-known-hosts-manage` should be removed or deprecated. Lexe does not need to manage
the developer's `known_hosts` file in native mode, and disabled host-key checking already
avoids test churn. The existing option currently means "force accept-new" rather than
lifecycle management, which is misleading.


## Direct SSH behavior

The shared `ssh()` helper should build this shape:

```text
ssh [explicit Lexe overrides] <destination> [remote command]
```

When there are no overrides, the shape is exactly:

```text
ssh <destination> [remote command]
```

Lexe should continue to quote the remote command safely. Override injection should remain
scoped to exe.dev and `*.exe.xyz` destinations unless a future use case requires a broader
scope.


## Docker over SSH behavior

Docker's `DOCKER_HOST=ssh://<host>` support starts `ssh` as a child process. When explicit
Lexe overrides exist, Lexe should provide a temporary wrapper through `PATH` with this
conceptual form:

```sh
#!/bin/sh
exec /resolved/path/to/ssh <explicit Lexe overrides> "$@"
```

The wrapper must satisfy these requirements:

- Resolve the real SSH executable before modifying `PATH`, preventing wrapper recursion.
- Shell-quote the executable and every generated argument.
- Do not pass `-F`.
- Do not set `HOME` or otherwise redirect OpenSSH's standard config discovery.
- Preserve the caller's environment, including `SSH_AUTH_SOCK` and `PATH` after the
  wrapper entry.
- Exist only for the duration of the Docker operation.

Because the wrapper adds command-line options without replacing config discovery, OpenSSH
still reads the developer's config. Explicit Lexe options take precedence where intended.

When no overrides exist, `docker_client_env()` should yield an empty mapping and create no
wrapper. Docker will then find and invoke SSH exactly as it would outside Lexe.


## `docker pussh` behavior

`docker pussh` has plugin-specific SSH inputs in addition to invoking SSH. Continue to
derive its `--ssh-key` argument and `SSH_STRICT_HOST_KEY_CHECKING` environment variable
from the shared policy when the corresponding overrides are explicit.

The temporary SSH wrapper should also be present when explicit overrides exist. This
covers both the plugin's current implementation and Docker commands using `DOCKER_HOST`,
without relying on the destination hostname appearing in a particular argument position.

In native mode, Lexe must pass neither plugin-specific SSH options nor the wrapper
environment.


## Integration tests

Integration tests should construct explicit SSH options in their pytest fixture:

```text
identity file: ~/.ssh/id_lexe_exe_dev_tests
host-key checking: disabled
known-hosts file: /dev/null
identities only: yes
identity agent: none
```

The test fixture should fail early with a clear message if the dedicated key is missing.
It should not silently fall back to a personal key or agent. The integration-test command
remains explicit and opt-in:

```bash
pytest -m integration
```

The live suite should exercise all three transports:

1. Direct SSH during provision and an explicit reachability command.
2. `docker pussh` during deploy.
3. A Docker command using `DOCKER_HOST=ssh://...`, as exercised by deploy and status.

Cleanup must continue to destroy only VMs belonging to apps under `examples/`.


## Implementation outline

1. Change the SSH option model so omitted host-key options mean inherit.
2. Replace separate option-building branches with one function that returns explicit
   OpenSSH arguments in stable order.
3. Use those arguments directly in `ssh()`.
4. Replace the temporary config and `ssh -F` wrapper with an argument-only wrapper.
5. Skip wrapper creation entirely when the shared argument list is empty.
6. Keep the `docker pussh` adapter, but derive it from the same effective option value.
7. Remove the legacy `LEXE_USE_EXE_DEV_TEST_KEY` compatibility path and unused SSH helper
   code once no callers depend on them.
8. Update the integration fixture to use `~/.ssh/id_lexe_exe_dev_tests` and explicit
   overrides.
9. Update CLI help and project documentation to distinguish inherited behavior from
   explicit test overrides.


## Test plan

Add or update unit tests for these cases:

- Default direct SSH receives no Lexe-generated SSH arguments.
- Default Docker operations receive no wrapper, identity option, or host-key environment
  variable.
- A configured user SSH file is not bypassed; generated wrappers contain no `-F` option.
- An explicit key produces identical identity, agent, and identities-only behavior for
  direct SSH, `docker pussh`, and Docker over SSH.
- Disabled host-key checking produces identical strict-checking behavior for all three
  transports.
- Wrapper arguments and paths are shell-quoted safely.
- The real SSH executable is resolved before the temporary wrapper is added to `PATH`.
- CLI parsing distinguishes omitted host-key behavior from an explicit override.
- Deprecated or removed `known_hosts` options produce the agreed compatibility behavior.

Run the existing unit suite, then run the opt-in integration suite against the example
apps. A manual regression check should also deploy with an SSH configuration that provides
`IdentityAgent ~/.1password/agent.sock` under `Host *`, without exporting a separate
`SSH_AUTH_SOCK` value.


## Acceptance criteria

- If direct `ssh <vm>.exe.xyz` works using a developer's SSH config and agent,
  `lexe deploy`, `lexe status`, and `lexe exec` work with no SSH-specific Lexe options.
- Native-mode Lexe does not pass `-F`, create an SSH wrapper, force a key, alter host-key
  checking, or mutate `known_hosts` itself.
- Integration tests authenticate only with `~/.ssh/id_lexe_exe_dev_tests` and work without
  a personal SSH agent.
- Integration tests do not add or remove entries in the developer's `known_hosts` file.
- Direct SSH, `docker pussh`, and Docker over SSH honor the same explicit overrides.
- Existing provision, deploy, status, exec, and destroy behavior remains unchanged apart
  from the corrected SSH inheritance semantics.


## Questions

1. Should we remove `--ssh-known-hosts-manage` immediately, or keep it for one release as
   a deprecated compatibility option? The recommendation is to remove it now if Lexe has
   no external users depending on it; its name does not match its current `accept-new`
   behavior.

   Remove it immediately.

2. Should an explicit `--ssh-host-key-check` force `StrictHostKeyChecking=yes`, or should
   we simplify the CLI to only `--no-ssh-host-key-check` with inherited behavior as the
   default? The recommendation is the simpler one-way opt-out.

   I agree with the recommendation for the simpler one-way opt-out.

3. Should the integration suite require the standardized key at
   `~/.ssh/id_lexe_exe_dev_tests`, or support an environment variable that points to
   another test key? The recommendation is to require the standardized path initially so
   test identity remains deterministic and easy to diagnose.

   I agree with the recommendation to keep the standardized path.

4. Is disabling host-key checking acceptable for the integration suite, or should tests
   use an isolated temporary `known_hosts` file populated for each VM? Disabling checks is
   simpler and matches the current test intent; an isolated file provides stronger
   verification at the cost of additional provisioning logic.

    - We should CHECK the host key when doing provisioning steps to exe.dev. They publish
      the key at SHA256:JJOP/lwiBGOMilfONPWZCXUrfK154cnJFXcqlsi6lPo and presumably the
      developer will have that in their approved hosts already.

    - But we should skip host checking for the newly created test vms. They are only going
      to exist for the length of the tests. There is no reason to care about them.
