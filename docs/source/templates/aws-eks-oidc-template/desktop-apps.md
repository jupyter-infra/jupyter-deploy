# Desktop Apps

Users can open workspaces in **VS Code**, **Cursor** or **Kiro** running on their own machine.
The editor connects to the workspace over SSH via the cluster's HTTPS entry point.

![Desktop apps](diagrams/desktop-apps.svg)

The [kubectl-workspace](https://github.com/jupyter-infra/kubectl-workspace) plugin requests a
short-lived connection token from the **Jupyter K8s** operator with the user's GitHub identity,
then opens the SSH tunnel through Traefik to the workspace.

## Enable desktop apps

Set the flag in the `overrides:` block of `variables.yaml`, then run `jd config` and `jd up`:

```yaml
overrides:
  enable_default_vscode_app: true
```

Users then find a **VS Code** card in the Web UI, plus a **VS Code GPU** card when
`enable_default_gpu_pool` is on. With `workspace_namespaces`, list `vscode` (and `vscode-gpu`)
in the `templates` of each namespace that offers them; see [Team Isolation](team-isolation.md).

A **Kiro Crew** card (`app: kirocrew`) runs the same image over the same connection; see
[Kiro Crew](kiro-crew.md).

## Connect from your machine

Install the [kubectl-workspace](https://github.com/jupyter-infra/kubectl-workspace) plugin, and
configure `kubectl` for the cluster as the kubectl access page of the [Web UI](web-ui.md)
describes. Then:

```bash
# once per cluster: write the SSH configuration entry
kubectl workspace ssh-config --write --context <context>

# open a workspace in your desktop editor
kubectl workspace open <workspace> --editor <vscode|cursor|kiro>

# or connect from any SSH client
ssh <workspace>.<namespace>.<cluster>.jk8s
```

Each editor needs its Remote-SSH extension. Refer to the plugin's README for the editor setup.

Desktop app workspaces have no idle shutdown: stop them from the Web UI or with
`jd server stop`.

## Manage desktop app workspaces

```bash
# logs of the workspace container, or of the ws-proxy sidecar that relays SSH
jd server logs --name my-workspace --scope default
jd server logs --name my-workspace --scope default --service ws-proxy

# open an interactive shell in the workspace container
jd server connect --name my-workspace --scope default

# status and vulnerabilities of the VS Code image
jd image status --name vscode
jd image vulnerabilities --name vscode
```

## Add custom cards

A `workspace_templates` card with `app: vscode` opens in desktop apps. List it in the
`templates` of a `workspace_nodepools` entry, an accelerator pool when it sets `gpus`:

```yaml
overrides:
  workspace_templates:
    # ... the other cards ...
    - name: vscode-gpu-p
      app: vscode
      display_name: VS Code GPU
      gpus: "1"
      cpu: "22"
      memory: "200Gi"
  workspace_nodepools:
    # ... the cpu pool ...
    - name: workspace-gpu-p
      instance_families: p4d,p5,p5en
      disk_size_gb: "200"
      max_cpu: "384"
      max_memory: "3000Gi"
      accelerator: nvidia
      templates: vscode-gpu-p
```

## Turn off desktop apps

Setting `enable_default_vscode_app` back to `false` removes the VS Code cards and the WebSocket
access strategy. The strategy and the VS Code image stay while a Kiro Crew card is on.
