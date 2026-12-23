# Error

Transferring image to remote VM...
 • Connecting to mxd-process-studio.exe.xyz...

SSH keys are required to access exe.dev.
Please create a key with 'ssh-keygen -t ed25519' and try again.

rsyring@mxd-process-studio.exe.xyz: Permission denied (publickey,keyboard-interactive).
ERROR: Failed to connect to remote host via SSH: mxd-process-studio.exe.xyz
 ! Cleaning up after error...
Traceback (most recent call last):
  File "/home/rsyring/.local/bin/lexe", line 10, in <module>
    sys.exit(main())
             ~~~~^^
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/core.py", line 1524, in __call__
    return self.main(*args, **kwargs)
           ~~~~~~~~~^^^^^^^^^^^^^^^^^
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/core.py", line 1445, in main
    rv = self.invoke(ctx)
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/core.py", line 1912, in invoke
    return _process_result(sub_ctx.command.invoke(sub_ctx))
                           ~~~~~~~~~~~~~~~~~~~~~~^^^^^^^^^
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/core.py", line 1308, in invoke
    return ctx.invoke(self.callback, **ctx.params)
           ~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/core.py", line 877, in invoke
    return callback(*args, **kwargs)
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/decorators.py", line 93, in new_func
    return ctx.invoke(f, obj, *args, **kwargs)
           ~~~~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/home/rsyring/.local/share/uv/tools/lexe/lib/python3.14/site-packages/click/core.py", line 877, in invoke
    return callback(*args, **kwargs)
  File "/home/rsyring/projects/lexe-pkg/src/lexe/cli.py", line 65, in deploy
    Deploy(config_opts, allow_dirty=allow_dirty, restart_all=restart_all).run()
    ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~^^
  File "/home/rsyring/projects/lexe-pkg/src/lexe/deploy.py", line 67, in run
    sub_run(
    ~~~~~~~^
        'docker',
        ^^^^^^^^^
    ...<5 lines>...
        env=(docker_pussh_env(self.opts) or {}) | docker_env,
        ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
    )
    ^
  File "/home/rsyring/projects/lexe-pkg/src/lexe/procs.py", line 49, in sub_run
    result = subprocess.run(args, **kwargs)
  File "/home/rsyring/.local/share/uv/python/cpython-3.14.3-linux-x86_64-gnu/lib/python3.14/subprocess.py", line 577, in run
    raise CalledProcessError(retcode, process.args,
                             output=stdout, stderr=stderr)
subprocess.CalledProcessError: Command '('docker', 'pussh', 'mxd-probu:v2026-06-22-244b5aa', 'mxd-process-studio.exe.xyz')' returned non-zero exit status 1.


# GPT Analysis

The problem is in `lexe`, not `mxd-probu`.

Lexe’s deploy path prepends a wrapper `ssh` into `PATH` before it runs `docker pussh` ([deploy.py](/home/rsyring/projects/lexe-pkg/src/lexe/deploy.py:54), [deploy.py](/home/rsyring/projects/lexe-pkg/src/lexe/deploy.py:66)). That wrapper calls `ssh -F <temp-config>` ([procs.py](/home/rsyring/projects/lexe-pkg/src/lexe/procs.py:195)), and the temp config only carries Lexe’s host-key settings plus an optional explicit key ([procs.py](/home/rsyring/projects/lexe-pkg/src/lexe/procs.py:155)). Your normal SSH setup gets 1Password from `Host *` in [~/.ssh/config](/home/rsyring/.ssh/config:9), but that user config is effectively bypassed in the wrapped path, so `docker pussh` never sees `IdentityAgent ~/.1password/agent.sock`.

The simplest workaround is:

```bash
lexe --no-ssh-known-hosts-manage deploy
```

That should stop Lexe from injecting the temp `ssh` wrapper, which lets `docker pussh` use your normal `~/.ssh/config` and 1Password agent again.

If you want to keep Lexe’s wrapper behavior, the other workaround to try is:

```bash
SSH_AUTH_SOCK="$HOME/.1password/agent.sock" lexe deploy
```

I couldn’t verify the live SSH connection from this sandbox because outbound DNS/network is blocked here, but the local code path lines up very cleanly with the failure you saw.

If you want to fix `lexe` itself, the right change is in `docker_client_env()`: build the wrapper with explicit `ssh -o ... -i ...` flags instead of `ssh -F <temp-config>`, so user SSH config like `IdentityAgent` still applies.
