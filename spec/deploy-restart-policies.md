# Explicit restart policies for deployed services

`lexe deploy` requires an explicit restart policy for each service it will deploy.
Automatic VM reboots make an omitted policy easy to discover only after an app
stays offline. Compose remains the source of the container's policy.


## Deploy preflight

- Validate the effective Compose model in both deploy modes before building or
  transferring an image, running hooks, or changing containers. Use the files,
  interpolation environment, profiles, and service selection for that deploy,
  including dependencies selected by Compose.
- Accept service-level `restart` and `deploy.restart_policy.condition`. For
  long-running services, use a policy that resumes the container after Docker
  starts. An explicit `restart: "no"` is valid for an intentional opt-out, such
  as a one-shot service. Report all services missing a policy in one error.
  [Docker restart policies](https://docs.docker.com/engine/containers/start-containers-automatically/).
- Keep rendered configuration and raw validation output private. Preserve the
  existing environment-variable rules for each deployment mode.


## Contingent services

Build deploys can reuse containers for services marked `contingent` in
`lexe.yaml`. After a successful deployment that preserves those containers,
compare their actual restart policies with the resolved policies and warn on
drift. Name affected services and tell the operator that
`lexe deploy --restart-all` will recreate them. A failed inspection warns without
turning a completed deployment into a failure. Services brought in by Compose as
dependencies also go through preflight.


## Validation

- [x] Confirm both modes stop before making changes and report all missing
  policies, including missing policies on selected dependencies.
- [x] Verify both policy forms, their precedence, explicit opt-outs, and Compose
  override handling.
- [x] Verify retained contingent container drift produces a warning and matching
  policies stay quiet. Keep resolved configuration and inspection output private.
- [x] Verify an optional unset variable does not mask an unrelated Compose error
  in a build deployment without env-config.
- The local suite passed 132 tests. The three live exe.dev integration tests were
  skipped. All three example manifests passed the new preflight using local Compose.
