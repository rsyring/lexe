# Automatic host updates for exe.dev VMs

`lexe provision` will enable unattended Ubuntu package updates on new and existing
Lexe-managed exe.dev VMs. Putting the policy in provisioning gives new VMs an
update schedule before their first deploy and keeps host patching independent of
application releases. [Original Lexe spec](2026-04-18-create-lexe.md#app--vm-setup).


## What Kilo does

Kilo installs two APT files. One refreshes package lists, downloads available
updates, and runs unattended upgrades daily, with weekly cache cleanup. The other
allows Ubuntu security and stable updates, ESM where available, and selected
third-party repositories. It also requires AC power, schedules required reboots at
03:30, and removes unused packages. Kilo's wider APT setup manages Ubuntu mirrors
and the hardware enablement kernel. [Kilo APT setup](../../kilo-src/infra/apt-config.py),
[schedule](../../kilo-src/infra/apt-config/apt-auto-upgrades),
[upgrade policy](../../kilo-src/infra/apt-config/apt-unattended-upgrades).


## Server update policy

- Refresh APT package lists and apply eligible upgrades daily using Ubuntu's
  packaged `unattended-upgrades` and systemd timers. Allow the official Ubuntu
  release, security, and stable `-updates` pockets for the VM's release, plus ESM
  security updates where already available. Use an explicit effective allowlist
  so existing APT list entries cannot silently add other origins.
  [Ubuntu Server automatic updates](https://ubuntu.com/server/docs/how-to/software/automatic-updates/).
- Use distro defaults for package cleanup and logging. Leave Kilo's mirror and
  hardware enablement changes, desktop repositories and tooling, and AC-power
  requirement out of the server policy. Scope the policy to host APT packages.
- Use Kilo's 03:30 reboot time in the VM's timezone when an update requires a reboot,
  including when users are logged in. Verify guest-initiated reboot and workload recovery
  on an example VM before rolling this out. Package updates may restart individual
  services during the update run under Ubuntu's normal behavior.
  [Ubuntu reboot and service restart behavior](https://ubuntu.com/server/docs/how-to/software/automatic-updates/#reboots).


## Provisioning behavior

- Apply the policy over the existing VM SSH connection after SSH readiness, in the common
  path for build and Compose projects and before public proxy setup. Rerunning
  `lexe provision` applies the same policy to an existing project VM. Lexe owns the update
  policy and can replace conflicting settings. Use the default Ubuntu 24.04-based exeuntu
  image as the initial validation target. [Provision flow](../src/lexe/provision.py),
  [exeuntu image source](https://github.com/boldsoftware/exeuntu/blob/main/Dockerfile).
- Enable Docker at boot so Compose restart policies take effect even before the
  first Docker client connects.
- exe.dev applies Ubuntu fixes when it rebuilds the image used for new VMs. Its
  public docs describe standard systemd timers for scheduled work. No provider
  schedule for applying APT updates to existing VMs was identified.
  [Image rebuild change](https://github.com/boldsoftware/exeuntu/commit/99ac144c9e61fdef2bcdbe67881d1d67084fbb8c),
  [exe.dev on VM timers](https://blog.exe.dev/persistent).
- Ensure `unattended-upgrades` is installed. The published exeuntu image masks
  `apt-daily.timer` and `apt-daily-upgrade.timer`. Unmask both, enable them at boot, and
  start them after the desired APT policy is in place. The APT upgrade job invokes
  `unattended-upgrade`. The separate `unattended-upgrades.service` is outside the
  scheduling step.
  [exeuntu systemd configuration](https://github.com/boldsoftware/exeuntu/blob/main/Dockerfile),
  [Ubuntu unattended-upgrade man page](https://manpages.ubuntu.com/manpages/noble/man8/unattended-upgrade.8.html).
- Enable APT's global periodic switch as well as the daily settings. The Ubuntu
  container base can set `APT::Periodic::Enable` to `0` in a later APT drop-in,
  which stops periodic updates even with active timers. Verify the effective
  APT policy and that both timers are enabled and active.
  [exeuntu unattended-upgrades issue](https://github.com/boldsoftware/exeuntu/issues/8).
- Report the VM and failed step if provisioning cannot establish that state.
  Allow a bounded wait for APT locks if package installation is needed. A rerun
  should repair partial setup or drift and skip package installation and file
  writes when the VM is already configured. Provisioning configures the schedule
  without explicitly running a full upgrade or reboot.


## Rollout to existing VMs

Confirm that long-running Compose services have an appropriate restart policy before
enabling automatic maintenance. The examples use `restart: unless-stopped`. Deploy any
restart policy changes before rerunning `lexe provision` on a VM that already hosts an
app.
[Docker restart policies](https://docs.docker.com/engine/containers/start-containers-automatically/).


## Validation

- [x] Exercise both project modes in provision tests, including new and existing
  VMs, an already-configured VM, and a failure establishing the update policy.
- [x] Check the generated policy with the local APT parser and confirm the timer
  status output against local systemd. The read-only provisioning and status
  tests pass, and Compose configuration resolves the examples' restart policies.
- [x] Verify the policy writer creates, preserves, and replaces temporary
  configuration files as needed.
- [x] On a disposable Hello example VM, verify effective APT settings and origins,
  both timers' next run times and service units, and an unattended upgrade dry
  run. Disable the timers and change the APT policy, then verify that
  reprovisioning repairs both.
- [ ] Verify a timer-triggered upgrade job reaches the unattended-upgrades backend.
- [ ] Schedule and cancel a timed shutdown through the guest. After a
  guest-initiated reboot, verify that the timers remain active and probe the
  example app before any Docker client connects.
