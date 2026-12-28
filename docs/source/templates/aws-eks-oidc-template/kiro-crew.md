# Kiro Crew

[**Kiro Crew**](https://github.com/kirodotdev/KiroCrew) is an open source workspace for
development work with AI agents. Its gateway is the server that runs the agents and keeps their
sessions, memory and schedules. Users work with a gateway from the **Kiro Crew** desktop app, from
the dashboard the gateway serves, or with the `kirocrew` command.

With the `enable_default_kirocrew_app` template variable set to `true`, users run a gateway in a
workspace and work with it from the desktop app on their own machine, where the workspace appears
as a Remote Crew. The template then offers the preset's `kirocrew` card in the namespaces whose
`workspace_namespaces` entry lists `kirocrew` in `templates`, or in the single `default` namespace
when you declare no namespaces.

A Kiro Crew workspace is a VS Code workspace (see [Remote Access](remote-access.md)) that also
runs the gateway. It uses the same image, SSH server and `ws-proxy` sidecar, and its terminals
have the same **Claude Code** and **Codex** agents, so users open it in **VS Code**, **Cursor** or
**Kiro** as well.

Set the flag in the `overrides:` block of `variables.yaml`, then run `jd config` and `jd up`:

```yaml
overrides:
  enable_default_kirocrew_app: true
```

The flag adds the `kirocrew` card to the `workspace_nodepools` entry with alias `cpu`.
Listing a card with `app: kirocrew` in a pool's `templates` turns Kiro Crew on too, flag or not.

A Kiro Crew card needs what a VS Code card needs. Unless a VS Code card is already on, the first
apply builds the VS Code image, copies the `ws-proxy` sidecar image into the deployment's ECR, and
restarts the operator and Authmiddleware once; running workspaces keep running.

An upgrade of a deployment that sets `workspace_app_vscode_image_name` itself needs one more step.
The default name follows the template version, so an upgrade builds the image into a new
repository. A name of your own keeps the repository and the tag, and a node that already holds
that tag does not pull the image again: the container of a Kiro Crew workspace then fails to
start there, since the older image has no `tini`. Increment `workspace_app_vscode_image_build`
with the upgrade.

## What a workspace runs

The Kiro Crew card starts the VS Code image with a command of its own: `tini` as the first
process, then a script that starts the SSH server and keeps one gateway running beside it.

- **Install at the first start**: **Kiro Crew** is not part of the image. The first start of a
  workspace installs the release the image pins onto the workspace's home volume, with
  **Kiro Crew**'s own installer, which verifies the release's signature and the checksum of what it
  downloads. The install takes about a minute and puts the `kirocrew` command on the `PATH` of
  the workspace's terminals. Later starts use what the volume holds.
- **Volume**: with what the gateway then downloads for itself, **Kiro Crew** takes about 2.5 GB
  of the home volume. A Kiro Crew workspace therefore asks for at least 5Gi, and for 10Gi by
  default.
- **Reachable while it installs**: the SSH server starts first, so the workspace is `Running` and
  open to editors before the gateway answers.
- **Loopback only**: the gateway listens on `127.0.0.1:5476` in the pod. The card adds no port,
  Service or route to a VS Code card's, and the workspace-ingress NetworkPolicy admits nothing on
  that port. The desktop app reaches the gateway through an SSH port forward, over the connection
  that [Remote Access](remote-access.md) authorizes.
- **Remote Control off**: left to its default, **Kiro Crew** also hosts a gateway on the Kiro
  relay once its user signs in to Kiro with a company account, so that this account reaches the
  gateway from other devices without passing the deployment's sign-in. The first start of a
  workspace stores that setting as off. A user turns it on with `kirocrew remote-control on`
  followed by `kirocrew restart`, and no later start changes a stored setting.
- **One gateway, kept running**: when the gateway ends, the script starts it again, after a wait
  that doubles with each failure up to a minute. `kirocrew restart` starts a gateway of its own,
  which the script leaves to run.
- **Size**: a workspace requests 1 CPU and 4Gi of memory, with limits of 4 CPUs and 8Gi. Users
  pick between 4Gi and 32Gi of memory when they create one: the gateway alone holds about 1.5Gi.

The install downloads from `download.crew.kiro.dev`, `kas.crew.kiro.dev`, `github.com`,
`release-assets.githubusercontent.com`, `releases.astral.sh`, `pypi.org` and
`files.pythonhosted.org`. The gateway then reaches **Kiro Crew**'s own services and content
delivery hosts for its updates, models and usage metrics. Workspaces reach all of them unless you
restrict the cluster's egress.

## Connect the desktop app

Install the [kubectl-workspace](https://github.com/jupyter-infra/kubectl-workspace) plugin,
configure `kubectl` for the cluster, and install the SSH configuration entry once per cluster, as
[Remote Access](remote-access.md#connect-from-your-machine) describes:

```bash
kubectl workspace ssh-config --write --context <context>
```

Then add the workspace in the **Kiro Crew** desktop app, under **Settings → Remote Crew**:

1. Add an instance and give it a name.
2. Set **SSH host / alias** to the workspace's alias, `<workspace>.<namespace>.<cluster>.jk8s`.
   Keep the remote port at `5476`.
3. Click **Connect**.

The app opens the SSH tunnel through the alias, signs in to the gateway by itself, and shows the
workspace's dashboard as a Remote Crew. Refer to **Kiro Crew**'s
[Remote Crew documentation](https://github.com/kirodotdev/KiroCrew/blob/main/src/kiro_crew/docs/remote-crew.md)
for the app's side.

Chat sessions need a Kiro sign-in: each user signs in once in that dashboard, under its own
**Settings → Kiro account**. The sign-in stays on the workspace's home volume, so a stop and a
start keep it.

## Updates

The release the image pins decides what a new workspace starts with, and no start replaces what a
volume already holds. The copy on the volume is updated in place, when its user asks for it:

- **From the dashboard or a terminal**: an available update shows on the dashboard's top bar and
  under **Settings → About**, where **Update** applies it at the gateway's next restart. In a
  terminal, `kirocrew update` followed by `kirocrew restart` does the same.
- **From the desktop app**: the app offers to update a workspace whose version differs from its
  own, and restarts the gateway afterwards.
- **Overnight**: with **Update overnight** turned on under **Settings → About**, the gateway
  prepares a newer release and restarts onto it shortly after midnight, in UTC unless the user
  sets a time zone in **Kiro Crew**. Chats that were running resume after the restart.

A later template release may move the pin. To install the pinned release again, for instance
after a broken update, run `kirocrew-install` in a terminal of the workspace.

## Agents and their sandbox

**Kiro Crew** runs the commands of its agents inside a sandbox made of Linux user and mount
namespaces, and refuses to run them where it cannot build one. The template leaves that setting
alone. On the template's nodes the sandbox works as is. If you apply a seccomp or AppArmor profile
that forbids user namespaces to workspace pods, **Kiro Crew** stops running agent commands instead
of running them unprotected; its gateway and dashboard keep working.

The pod's CPU and memory limits bound what the agents use. **Kiro Crew**'s own ceilings per agent
rely on systemd, which a container does not run.

## Logs and shell access

`jd server logs` shows the lines of the start script, which begin with `kirocrew-start:`, the
installer's output and the output of a gateway that the script started. A gateway that
`kirocrew restart` started writes to **Kiro Crew**'s own log instead. `kirocrew logs` prints that
log, whichever way the gateway started.

`jd server exec` runs with the image's own `PATH`, so name the command by its path there:

```bash
jd server exec --name <workspace> --scope <namespace> -- /home/jovyan/.local/bin/kirocrew doctor
```

In a terminal opened over SSH, `kirocrew` is on the `PATH`. Run `kirocrew restart` from such a
terminal: a gateway started through `jd server exec` gets the environment of the image, not the
one the start script sets up for it.

## Limits

- **No idle shutdown**: nothing in a Kiro Crew workspace reports activity to the operator yet, so
  Kiro Crew cards carry no idle policy and `workspace_templates` configs with `app: kirocrew`
  refuse `idle_minutes`. Stop a workspace from the Web UI or with `jd server stop`.
- **Private only**: the gateway holds its owner's Kiro sign-in, so `workspace_templates` configs
  with `app: kirocrew` refuse `access: shared`.
- **No browser app**: the Web UI lists Kiro Crew workspaces and starts and stops them; its Open
  button targets a browser URL, which a Kiro Crew workspace does not serve.
- **Usage metrics**: **Kiro Crew** sends product usage metrics to its maker by default. A user
  turns them off with `kirocrew telemetry disable` in a terminal of the workspace.
- **Remote Control is the user's choice**: the template stores it as off and does not lock it. To
  rule it out, keep workspaces from reaching the relay's hosts, which the Remote Crew
  documentation lists.

## Custom Kiro Crew cards

A `workspace_templates` card with `app: kirocrew` is a Kiro Crew card on the pool that lists it,
with the same keys as a VS Code card. With `gpus`, an accelerator pool must list it, as for the
`vscode-gpu-p` card of [Remote Access](remote-access.md#custom-vs-code-cards).

## Turning it off

Setting `enable_default_kirocrew_app` back to `false` removes the Kiro Crew card, unless a pool
still lists a Kiro Crew card by name; the card stays declared in `workspace_templates`. When no
VS Code or Kiro Crew card is left, the VS Code image and the WebSocket access strategy go too.
Delete the Kiro Crew workspaces first: `jd config` refuses to remove a template a live workspace
still uses.
