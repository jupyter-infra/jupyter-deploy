# Team Isolation

The template controls access via GitHub teams. Two variables decide who gets in and in which
Kubernetes namespace they can run workspaces:

- `oauth_allowed_teams`: the GitHub teams that may sign in, each in `org:team` format.
- `workspace_namespaces`: the Kubernetes namespaces where workspaces run.

**Dex** rejects any user who does not belong to one of the teams listed in `oauth_allowed_teams`.

![Team isolation](diagrams/team-isolation.svg)

## Single namespace

Leave `workspace_namespaces` empty (the default) to run every workspace in the `default` namespace.
Every team in `oauth_allowed_teams` may then create workspaces there.

```bash
# pass each team as a separate flag
jd config --oauth-allowed-teams my-org:ml --oauth-allowed-teams my-org:platform
jd up
```

## Multiple namespaces

To isolate teams from each other, list one entry per namespace in the `overrides:` block
of `variables.yaml`, then run `jd config` and `jd up`:

```yaml
overrides:
  oauth_allowed_teams:
    - my-org:ml
    - my-org:platform
  enable_default_gpu_pool: true
  workspace_namespaces:
    - name: default
      teams: my-org:ml,my-org:platform
      templates: jupyterlab-shared
    - name: team-ml
      teams: my-org:ml
      templates: jupyterlab-shared,jupyterlab-gpu
```

The GPU pool that `enable_default_gpu_pool` turns on offers the `jupyterlab-gpu` card, and any GPU card
you list in its `templates`; see [AutoScaling](autoscaling.md).

Users may create, manage and access workspaces in all the namespaces associated with their GitHub team.

A user in several teams, such as Carol in the diagram above, may work in all the associated namespaces.

| Key | Required | Value |
|---|---|---|
| `name` | yes | Kubernetes namespace; must not start with `kube-` or `jupyter-k8s-`, nor name a namespace a platform component uses |
| `teams` | yes | Comma-separated GitHub teams in `org:team` format |
| `templates` | no | Comma-separated `workspace_templates` cards offered in the namespace, on top of the default card (alias `jupyterlab`); e.g. `jupyterlab-shared`, the preset's shared card, whose workspaces every member of the namespace has access to |
| `bedrock` | no | `"false"` to withhold Bedrock credentials from the namespace; see [Bedrock Integration](bedrock-integration.md) |
| `gid` | no | POSIX group id of the namespace, in `[1000, 1048575]` or `[1343225856, 2147483647]`; defaults to a hash of the name. Set it only to resolve a collision, before the first workspace: a namespace's gid never changes |

A few rules apply:

- **No namespace grants every team**: once you list namespaces, `default` admits only the teams
  of its own entry. List `default` explicitly to keep using it.
- **The first entry is the default namespace**: the Web UI and the `jd server` commands use
  it when you pass no `--scope`. `jd component` and `jd health` read the `jupyterlab` template
  from `default` when it is listed, else from the first entry.
- **Each namespace offers its own cards**: a namespace offers the default card, the first
  `workspace_templates` entry, plus the cards listed in its `templates` key. With no namespace
  declared, `default` offers every card. A namespace offers only the cards a `workspace_nodepools`
  entry lists: listing a dormant card in a namespace offers nothing.
- **Every team can read the shared namespace**: every team in `oauth_allowed_teams` gets read-only
  access to the `jupyter-k8s-shared` namespace, which holds the shared `WorkspaceTemplate` resources.

## A team must be in both lists

A team needs both variables: `oauth_allowed_teams` lets its members authenticate with **Dex**, and
access the **Web UI**.

Afterward, a `workspace_namespaces` entry grants permission to work in a particular Kubernetes namespace.
- `jd config` refuses a namespace team that is missing from `oauth_allowed_teams`: no login can
  ever carry it.
- `jd config` warns about an allowed team that no namespace lists: its members can sign in, but
  cannot create workspaces.

Admins listed in `admin_role_names` or `admin_user_names` may manage workspaces in every namespace,
regardless of team membership.

## Apply a team change

When `jd up` changes the allowlist, it rolls out a new **Dex** pod that serves it.

Users then sign in again. A token they already hold keeps their previous teams until it expires.

## Remove a namespace or a team

Removing or renaming a namespace entry deletes the namespace, with every workspace and volume
in it. To prevent accidental data loss, `jd config` refuses:
- removing a namespace that still holds a workspace: delete the workspaces first, or keep the entry;
- removing more than 5 namespaces in one change, so that it checks each one for live workspaces;
- removing a card that a live workspace still uses.

```{warning}
Removing a team from a namespace that holds workspaces only warns: the workspaces stay,
but their owners in that team lose access to them.
```
