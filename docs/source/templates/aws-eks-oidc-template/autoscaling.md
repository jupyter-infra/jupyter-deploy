# AutoScaling

The template scales capacity along three independent axes:
- **workspaces** stop themselves when idle to release the pods they hold;
- Kubernetes scales component deployments up or down to adjust for traffic load; 
- the **cluster** adds and removes nodes dynamically to fit the running pods.

Together they keep enough capacity for active work without paying for idle nodes.

## Workspace idle shutdown

To avoid paying for workspaces nobody is using, the **Jupyter K8s** operator stops workspaces
after a period of no activity. Stopped workspaces free their pods (and thus let Karpenter
reclaim now-empty nodes) while retaining their persistent storage, so
a user can start again where they left off. Refer to
[Idle Shutdown documentation](https://jupyter-k8s.readthedocs.io/en/latest/dive-deeper/workspace-lifecycle/idle-shutdown.html)
for more details.

You can control the default idle shutdown configuration with these variables:

| Variable | Default | Purpose |
|---|---|---|
| `workspaces_idle_shutdown_enabled` | `true` | Turn idle shutdown on or off. |
| `workspaces_idle_shutdown_timeout_default` | `60` | Minutes of idleness before shutdown, unless a user overrides it. |
| `workspaces_idle_shutdown_timeout_min` | `15` | Lowest timeout a user may set (admin floor). |
| `workspaces_idle_shutdown_timeout_max` | `480` | Highest timeout a user may set (admin ceiling, caps cost exposure). |

```{note}
Users can set their own timeout per workspace, bounded by the min and max you set.
The floor is also bound by the operator's idle-check cadence (5 minutes by default).
```

Restart a stopped workspace at any time:
- from the [WebUI](web-ui)
- with `jd`: `jd server start --name my-workspace`
- with `kubectl`: `kubectl patch workspace <name> --type=merge -p '{"spec":{"desiredStatus":"Running"}}'`

## Component autoscaling

The routing tier (Traefik, Authmiddleware, and the Web UI) scales its pod count with
[KEDA](https://keda.sh/), driven by the number of open connections Traefik reports to
Prometheus. As traffic rises, KEDA adds replicas; as it falls, it removes them (the Web
UI and Authmiddleware never scale below one replica).

```{note}
You do not need to configure this directly; the thresholds ship with the template.
```

## Node autoscaling

The cluster runs three kinds of node pool, each tuned for a different job:

| Pool | Role | Provisioner | Scaling |
|---|---|---|---|
| `platform` | Platform services (JupyterK8s operator, Karpenter, Keda, etc.) | EKS managed node group | Cluster Autoscaler, `platform_min_size`–`platform_max_size` |
| `routing` | Routing tier (Traefik, Dex, OAuth2 Proxy, Authmiddleware, Web UI) | Karpenter NodePool | Always-on; grows with the KEDA-scaled routing pods |
| `workspace-cpu` (or any pools you configure) | User workspace pods | Karpenter NodePool | Scale-to-zero |

The `platform` pool holds a small, stable set of control-plane services and stays within
its fixed size range, managed by the
[Cluster Autoscaler](https://github.com/kubernetes/autoscaler/tree/master/cluster-autoscaler).

[Karpenter](https://karpenter.sh/) provisions nodes for the `routing` and workspace pools
just-in-time: when a pod can't be scheduled, Karpenter launches a right-sized EC2 instance
for it, and consolidates or removes nodes once they're empty. This lets workspace pools
**scale to zero**: when the last workspace on a node stops (see idle shutdown above),
Karpenter reclaims the node, so idle capacity costs nothing.

You control node pools through admin variables:

| Variable | Default | Purpose |
|---|---|---|
| `platform_instance_types` | `["m5.large"]` | Instance types for the platform managed node group. |
| `platform_min_size` / `platform_max_size` | `2` / `3` | Size range for the platform node group. |
| `routing_instance_categories` | `["c", "m"]` | Instance categories Karpenter may pick for routing nodes. |
| `routing_max_cpu` / `routing_max_memory` | `32` / `128Gi` | Ceiling on total routing-pool capacity. |
| `workspace_nodepools` | `workspace-cpu` (alias `cpu`) and `workspace-gpu` (alias `gpu`) | List of workspace pools, each with its own instance families, CPU/memory ceilings and the cards it offers (`templates`); `alias` names the built-in pool the flags pick. |
| `workspace_templates` | `jupyterlab`, `jupyterlab-shared`, `vscode`, `kirocrew` and three GPU cards | Workspace cards; a card no pool entry's `templates` key lists is dormant. |
| `enable_shared_workspaces` / `enable_default_vscode_app` / `enable_default_kirocrew_app` | `true` / `false` / `false` | Add the `jupyterlab-shared` / `vscode` / `kirocrew` card to the pool with alias `cpu`. |
| `enable_default_gpu_pool` | `false` | Deploys the pool with alias `gpu` and the NVIDIA device plugin, and adds the GPU cards to it. |
| `node_expire_after` | `504h` | Maximum node lifetime before Karpenter recycles it. |

Add a CPU workspace pool by appending an entry to `workspace_nodepools`: no new
variables required. The `alias` key names the two built-in pools: `cpu`, which every
deployment needs and which takes the cards of the CPU flags, and `gpu`, which
`enable_default_gpu_pool` deploys. Set each alias on one entry at most; the template always
deploys a pool without an alias.

### GPU nodes

By default, this template does not provide access to GPU nodes.

To let users create workspaces on GPU nodes, set the `enable_default_gpu_pool` template variable to `true`.
The flag deploys the preset's `workspace-gpu` entry, the pool with alias `gpu` (`g4dn` to `g7e`
on-demand instances, fleet ceiling `max_gpus: "4"`), which is dormant until the flag is on. The flag adds
the preset's GPU cards to it by their `alias`: `jupyterlab-gpu`, `jupyterlab-gpu-shared` with
`enable_shared_workspaces`, and `vscode-gpu` with `enable_default_vscode_app` (see
[Remote Access](remote-access.md)).

```yaml
overrides:
  enable_default_gpu_pool: true
```

To offer another GPU shape, add a card that sets `gpus` to `workspace_templates`, and list its name in
the `templates` of the `gpu` pool; overriding `workspace_templates` or `workspace_nodepools` replaces the
preset list, so restate the entries you keep.
A card with `gpus` must also set `cpu` and `memory`; this shape fits `g4dn.xlarge`, the smallest size.
With a `workspace_namespaces` mapping, list the GPU card in the `templates` of each namespace that offers it.

```{note}
An AWS account that has never used GPU instances must first raise its
`Running On-Demand G and VT instances` service quota. Refer to the project's `TROUBLESHOOT.md` for more details.
```

### Advanced configuration

You can also configure GPU node pools yourself: write the `workspace_templates` and
`workspace_nodepools` entries directly. The template deploys a pool without an `alias` whether
the flag is on or off. In each `workspace_nodepools` entry:
- `accelerator: nvidia` installs the NVIDIA device plugin on the nodes and adds the
  `nvidia.com/gpu.present` label the plugin selects on;
- the optional `max_gpus` caps the fleet (absent means unbounded, up to the account's
  service quota);
- `templates` lists the `workspace_templates` cards the pool offers, each
  rendered as a workspace template pinned to the pool's role.

Here is an example of a custom GPU pool with its own card and idle workspace rule:

```yaml
workspace_templates:
  - name: jupyterlab-gpu-p
    gpus: "1"
    cpu: "22"
    memory: "200Gi"
    idle_minutes: "30"
workspace_nodepools:
  # ... the cpu pool, and the gpu pool if you keep the flag ...
  - name: workspace-gpu-p
    instance_families: p4d,p5,p5en
    disk_size_gb: "200"
    max_cpu: "384"
    max_memory: "3000Gi"
    accelerator: nvidia
    templates: jupyterlab-gpu-p
```

```{warning}
Delete GPU workspaces before removing their entry or turning the flag off:
doing so removes the pool their cards depend on.
```

## Inspect node pools

You can inspect the node pools in your cluster with the following commands:

```bash
jd pool list
jd pool show --name <pool>
jd pool status --name <pool>
```
