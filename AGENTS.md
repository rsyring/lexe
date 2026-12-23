# System Changes / Agent Permissions

IMPORTANT: the files you edit should only be in this local repo, NEVER anywhere else on
the system.

You, the agent, should NEVER run commands on the system that would make permanent changes.
We ALWAYS put our action plan into code or IAC before applying to the system.

You are ONLY ALLOWED to run READ-ONLY cli commands.

If you are ever confused about what you have permission to do, stop and ask.


## Exceptions

1. You ARE PERMITTED to run `uv add` commands in response to user instructions.


## `ssh exe.dev` safety

You are granted limited permissions to use `ssh exe.dev` which is working against a live
paid service running real apps.

You may ONLY run destructive commands against exe.dev when it is for one of our apps in
the `./examples` folder.


## exe.dev integration test SSH key

For integration tests against exe.dev VMs, use the dedicated key at
`tests/ssh-keys/id_lexe_exe_dev_tests` in this repo. The directory is gitignored.

`*.exe.xyz` SSH connections used by tests should prefer that key with `IdentitiesOnly yes`
and `IdentityAgent none` so tests do not depend on a 1Password-managed key.


## Conditional Instructions Index

1. At the start of every session, before responding to the first user prompt or doing any
   task-related work, you MUST ALWAYS look for the index file at
   `~/projects/agent-configs/conditional-instructions-local.yaml` and load it if present.
2. If the local index file is not present, load the remote
   [index file](https://raw.githubusercontent.com/rsyring/agent-configs/refs/heads/main/conditional-instructions.yaml).
3. You MUST NOT load any linked documents from the index UNLESS that document's `when`
   condition applies to the current task.
4. If neither index file can be loaded, stop and report that failure before answering the
   user substantively.
5. WHEN you load a document from the index, notify the user.


## File paths prefer dashes

Prefer dashes (`-`) in file paths and names instead of underscores.


## Local projects

If I reference a project by name, or just "projects", and it's otherwise ambiguous what I
mean, I probably mean ~/projects or something in it.
