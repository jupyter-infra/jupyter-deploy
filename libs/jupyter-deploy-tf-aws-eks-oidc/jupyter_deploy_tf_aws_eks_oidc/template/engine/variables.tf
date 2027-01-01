variable "cluster_name_prefix" {
  description = <<-EOT
    The prefix for the EKS cluster name.

    The template appends a unique deployment ID to ensure multiple
    deployments can coexist in the same AWS account and region.

    Recommended: jupyter-deploy-eks
  EOT
  type        = string

  validation {
    condition     = can(regex("^[a-zA-Z][a-zA-Z0-9-]*$", var.cluster_name_prefix))
    error_message = "cluster_name_prefix must start with a letter and contain only letters, digits, and hyphens."
  }

  validation {
    condition     = length(var.cluster_name_prefix) >= 1 && length(var.cluster_name_prefix) <= 42
    error_message = "cluster_name_prefix must be between 1 and 42 characters (template appends a 9-character suffix; IAM role names are limited to 64 characters)."
  }
}

variable "region" {
  description = <<-EOT
    The AWS region where to deploy the resources.

    Refer to: https://docs.aws.amazon.com/global-infrastructure/latest/regions/aws-regions.html

    Example: us-west-2
  EOT
  type        = string
}

variable "kubernetes_version" {
  description = <<-EOT
    The Kubernetes version for the EKS cluster.

    Refer to: https://docs.aws.amazon.com/eks/latest/userguide/kubernetes-versions.html

    Recommended: 1.37
  EOT
  type        = string
}

variable "domain" {
  description = <<-EOT
    The domain name where to add the DNS records for the workspace URLs.

    You must own this domain, and your AWS account must have a Route 53
    hosted zone for it.
    Refer to: https://docs.aws.amazon.com/Route53/latest/DeveloperGuide/welcome-domain-registration.html

    Example: mydomain.com
  EOT
  type        = string

  validation {
    condition     = can(regex("^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(\\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+$", var.domain))
    error_message = "domain must be a valid fully qualified domain name (e.g. mydomain.com)."
  }
}

variable "subdomain" {
  description = <<-EOT
    The subdomain prefix for the workspace URLs.

    For example, if you choose 'workspaces' and your domain is 'mydomain.com',
    the full URL will be 'workspaces.mydomain.com'.

    Example: workspaces
  EOT
  type        = string

  validation {
    condition     = can(regex("^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$", var.subdomain))
    error_message = "subdomain must be a valid DNS label (letters, digits, hyphens; max 63 characters; cannot start or end with a hyphen)."
  }
}

variable "oauth_app_client_id" {
  description = <<-EOT
    Client ID of the GitHub OAuth app that controls access to workspaces.

    You must create an OAuth app first in your GitHub account.
    1. Create a new OAuth app at: https://github.com/settings/applications/new
    2. 'Homepage URL': https://<subdomain>.<domain>
    3. 'Authorization callback URL': https://<subdomain>.<domain>/dex/callback
    4. Retrieve the Client ID

    Example: Ov23liAbCdEfGhIjKlMn
  EOT
  type        = string
}

variable "oauth_app_client_secret" {
  description = <<-EOT
    Client secret of the GitHub OAuth app that controls access to workspaces.

    1. Open https://github.com/settings/developers
    2. Select your OAuth app
    3. Generate a secret
    4. Retrieve and save the secret value

    Example: 00000aaaaa11111bbbbb22222ccccc33333ddddd
  EOT
  type        = string
  sensitive   = true
}

variable "oauth_allowed_teams" {
  description = <<-EOT
    List of GitHub teams to allow access, in 'org:team' format.

    Example: ["my-org:my-team", "my-org:another-team"]
  EOT
  type        = list(string)
  validation {
    condition     = alltrue([for t in var.oauth_allowed_teams : can(regex("^[^:\\s]+:[^:\\s]+$", t))])
    error_message = "Each entry in oauth_allowed_teams must be in 'org:team' format."
  }
}

variable "platform_instance_types" {
  description = <<-EOT
    EC2 instance types for the platform managed node group.

    Hosts control-plane-only pods: Karpenter, KEDA, operator, CoreDNS, cert-manager.
    Routing and workspace pods run on Karpenter-managed NodePools.
    Providing multiple types improves availability when one type is unavailable.

    Recommended: ["m5.large"]
  EOT
  type        = list(string)
}

variable "platform_disk_size_gb" {
  description = <<-EOT
    Root disk size in GiB for platform managed node group instances.

    Recommended: 50
  EOT
  type        = number

  validation {
    condition     = var.platform_disk_size_gb >= 20 && var.platform_disk_size_gb <= 16384
    error_message = "platform_disk_size_gb must be between 20 and 16384."
  }
}

variable "platform_min_size" {
  description = <<-EOT
    Minimum number of nodes in the platform managed node group.

    Must be >= 2 for HA across AZs (one node per AZ).

    Recommended: 2
  EOT
  type        = number

  validation {
    condition     = var.platform_min_size >= 2
    error_message = "platform_min_size must be >= 2 for HA across AZs."
  }
}

variable "platform_max_size" {
  description = <<-EOT
    Maximum number of nodes in the platform managed node group.

    Must be >= platform_min_size (>= 2).

    Recommended: 3
  EOT
  type        = number

  validation {
    condition     = var.platform_max_size >= 2
    error_message = "platform_max_size must be >= 2 (>= platform_min_size)."
  }

}

variable "karpenter_version" {
  description = <<-EOT
    Version of the Karpenter Helm chart to install.

    Refer to: https://github.com/aws/karpenter-provider-aws/releases

    Recommended: 1.15.5
  EOT
  type        = string
}

variable "keda_version" {
  description = <<-EOT
    Version of the KEDA Helm chart to install.

    Refer to: https://github.com/kedacore/charts/releases

    Recommended: 2.21.2
  EOT
  type        = string
}

variable "prometheus_version" {
  description = <<-EOT
    Version of the Prometheus Helm chart to install.

    Prometheus powers the KEDA scalers for Traefik (open connections),
    authmiddleware (request rate), and web-app (request rate).

    Refer to: https://github.com/prometheus-community/helm-charts/releases

    Recommended: 31.3.1
  EOT
  type        = string
}

variable "routing_max_cpu" {
  description = <<-EOT
    Max vCPU the routing node pool can provision across all routing nodes (e.g. "32").

    Routing pods are small (100m-500m CPU each). Set based on expected peak routing load.

    Recommended: 32
  EOT
  type        = string
}

variable "routing_max_memory" {
  description = <<-EOT
    Max memory the routing node pool can provision across all routing nodes (e.g. "128Gi").

    Recommended: 128Gi
  EOT
  type        = string
}

variable "workspace_nodepools" {
  description = <<-EOT
    Pools. Keys: name, alias, instance_families, disk_size_gb, max_cpu, max_memory, accelerator, role, max_gpus, templates.

    Each entry is a workspace Karpenter NodePool + EC2NodeClass pair.

    Supports multiple pools (e.g. CPU + GPU).

    Required keys per entry (all strings):
      name              - NodePool and EC2NodeClass name (e.g. "workspace-cpu")
      instance_families - comma-separated EC2 instance families (e.g. "c6i,m6i,r6i,c7i,m7i,r7i")
      disk_size_gb      - root volume size in GiB as a string (e.g. "50")
      max_cpu           - fleet CPU ceiling (e.g. "512")
      max_memory        - fleet memory ceiling (e.g. "2048Gi")

    Optional keys per entry (all strings):
      alias       - the built-in role the entry plays, "cpu" or "gpu"; each may be set
                    on one entry only, any other value fails the plan:
        cpu - no accelerator; always required. enable_shared_workspaces,
              enable_default_vscode_app and enable_default_kirocrew_app add
              their cards to it
        gpu - accelerator = "nvidia"; required by enable_default_gpu_pool, deployed
              only while that flag is on. The flag adds its GPU cards to it
                    An entry without an alias is always deployed and gets no flag cards
      accelerator - device stack the pool provides; "nvidia" is the only supported
                    value. Installs the NVIDIA device plugin, adds the
                    nvidia.com/gpu.present node label, and defaults role to the
                    pool name so accelerator pools are fenced by construction
      role        - node label/taint value; only workspace templates tolerating this
                    role schedule onto the pool (defaults to "workspaces", or to the
                    pool name when accelerator is set; an accelerator entry must not
                    use "workspaces", the default role, and no entry may use
                    "routing", the routing pool's role)
      max_gpus    - fleet GPU ceiling, the NodePool limit for nvidia.com/gpu
                    (e.g. "4"); optional, absent means unbounded (the account's
                    G/VT service quota is the backstop); requires accelerator

      templates   - comma-separated workspace_templates config names this pool
                    offers as cards; each referenced config renders one
                    WorkspaceTemplate pinned to this pool's role (see the
                    workspace_templates variable). A config no pool lists is
                    dormant: it renders nothing. The flags add the cards with
                    their aliases to the entries with the cpu and gpu aliases

    Example (the built-in pools, plus a custom GPU card on the gpu pool; the flags
    add the built-in cards):
      workspace_nodepools = [
        { name = "workspace-cpu", alias = "cpu", instance_families = "c6i,m6i,r6i", disk_size_gb = "50", max_cpu = "512",
          max_memory = "2048Gi", templates = "jupyterlab" },
        { name = "workspace-gpu", alias = "gpu", instance_families = "g4dn,g5,g6,g6e,g7,g7e", disk_size_gb = "100", max_cpu = "64",
          max_memory = "256Gi", max_gpus = "4", accelerator = "nvidia", role = "workspaces-gpu", templates = "pytorch-gpu" },
      ]
  EOT
  type        = list(map(string))

  validation {
    condition     = length(var.workspace_nodepools) >= 1
    error_message = "workspace_nodepools must contain at least one NodePool definition."
  }

  validation {
    condition     = alltrue([for p in var.workspace_nodepools : trimspace(lookup(p, "name", "")) != ""])
    error_message = "Each workspace NodePool entry must set name."
  }

  validation {
    condition     = length(distinct([for p in var.workspace_nodepools : lookup(p, "name", "")])) == length(var.workspace_nodepools)
    error_message = "workspace_nodepools names must be unique."
  }

  validation {
    condition = alltrue([
      for p in var.workspace_nodepools :
      can(tonumber(p["disk_size_gb"])) &&
      tonumber(p["disk_size_gb"]) >= 20 &&
      tonumber(p["disk_size_gb"]) <= 16384
    ])
    error_message = "Each workspace NodePool disk_size_gb must be a numeric string between 20 and 16384."
  }

  validation {
    condition = alltrue([
      for p in var.workspace_nodepools :
      !contains(keys(p), "max_gpus") || can(regex("^[1-9][0-9]*$", p["max_gpus"]))
    ])
    error_message = "Each workspace NodePool max_gpus, when set, must be a positive integer string."
  }

  validation {
    condition = alltrue([
      for p in var.workspace_nodepools :
      # lookup, not p["accelerator"]: || is eager pre-TF-1.10 and the index
      # would error on entries without the key.
      !contains(keys(p), "accelerator") || lookup(p, "accelerator", "") == "nvidia"
    ])
    error_message = "Each workspace NodePool accelerator, when set, must be \"nvidia\" (the only supported device stack)."
  }

  validation {
    # A GPU cap on a pool that provisions no GPUs would never bind.
    condition = alltrue([
      for p in var.workspace_nodepools :
      !contains(keys(p), "max_gpus") || contains(keys(p), "accelerator")
    ])
    error_message = "max_gpus is only valid on an entry that also sets accelerator."
  }

  validation {
    # Rendered as a node label value and taint value, which Kubernetes bounds.
    condition = alltrue([
      for p in var.workspace_nodepools :
      !contains(keys(p), "role") || can(regex("^[a-zA-Z0-9]([-a-zA-Z0-9_.]{0,61}[a-zA-Z0-9])?$", p["role"]))
    ])
    error_message = "Each workspace NodePool role, when set, must be a valid Kubernetes label value (alphanumeric plus -_., max 63 chars)."
  }

  validation {
    condition = alltrue([
      for p in var.workspace_nodepools :
      !contains(keys(p), "templates") || alltrue([for raw in split(",", lookup(p, "templates", "")) : trimspace(raw) != ""])
    ])
    error_message = "Each workspace NodePool templates key, when set, must be a comma-separated list of non-empty workspace_templates config names."
  }

  validation {
    # The routing pool's nodes carry this label/taint value; a workspace pool
    # sharing it would let workspace pods onto the always-on routing nodes.
    # Resolved role, not the raw key: an accelerator entry without an explicit
    # role takes its pool name as the role.
    condition = alltrue([
      for p in var.workspace_nodepools :
      (contains(keys(p), "role") ? p["role"] : (lookup(p, "accelerator", "") != "" ? lookup(p, "name", "") : "workspaces")) != "routing"
    ])
    error_message = "\"routing\" is reserved for the routing pool: no workspace pool may use it as its role, and an accelerator entry named \"routing\" must set an explicit role."
  }

  validation {
    # A shared role would let plain CPU workspaces schedule onto GPU nodes;
    # "workspaces" is always taken, the base jupyterlab template pins it.
    condition = length(setintersection(
      toset([for p in var.workspace_nodepools : lookup(p, "role", lookup(p, "name", "")) if lookup(p, "accelerator", "") != ""]),
      toset(concat([for p in var.workspace_nodepools : lookup(p, "role", "workspaces") if lookup(p, "accelerator", "") == ""], ["workspaces"])),
    )) == 0
    error_message = "An accelerator entry must not share a role with a non-accelerator entry or use \"workspaces\" (the non-accelerator default and the base jupyterlab template's role)."
  }
}

variable "workspace_templates" {
  description = <<-EOT
    Workspace cards. Keys: name, alias, app, access, volumes, gpus, cpu, memory, idle_minutes, display_name, description.

    Each entry is a card users create workspaces from. The card with alias
    "jupyterlab" is the default card and must be named "jupyterlab": every
    namespace offers it, and a workspace created without a card gets it. A namespace
    offers the others when its workspace_namespaces entry lists them in templates,
    or every card when no namespaces are declared.

    A workspace_nodepools entry offers a card by listing its name in the entry's
    templates key; the pool supplies placement (its role), the card its shape
    and copy. A card no pool lists is dormant: it renders nothing and, with
    app = "vscode" or "kirocrew", builds nothing; the default card must be listed.

    The flags offer cards by alias, which names the built-in role a card plays:
        jupyterlab            - the default card; always required
        jupyterlab-shared     - access = "shared"; required by enable_shared_workspaces
        vscode                - app = "vscode"; required by enable_default_vscode_app
        kirocrew              - app = "kirocrew"; required by enable_default_kirocrew_app
        jupyterlab-gpu        - gpus; required by enable_default_gpu_pool
        jupyterlab-gpu-shared - gpus, access = "shared"; required by both
                                enable_default_gpu_pool and enable_shared_workspaces
        vscode-gpu            - gpus, app = "vscode"; required by both
                                enable_default_gpu_pool and enable_default_vscode_app
    Each alias fixes the card's app, access and whether it sets gpus, and may be set on
    one card only; any other alias fails the plan. enable_shared_workspaces,
    enable_default_vscode_app and enable_default_kirocrew_app list their card
    on the pool with alias cpu; enable_default_gpu_pool lists the GPU aliases
    its flags need on the pool with alias gpu; a custom GPU card is listed by
    name. An alias whose flag is off is dormant, so the preset declares all
    seven. A card with gpus needs an accelerator pool.
    Pools sharing a role may list the same card; pools with
    different roles need distinct cards, since a WorkspaceTemplate pins one node
    selector.

    Required keys per entry (all strings):
      name         - WorkspaceTemplate name (e.g. "jupyterlab-gpu-p"); unique
    Optional keys per entry (all strings):
      alias        - the built-in role the card plays (see above); unset on custom
                     cards, which pools offer by name
      app          - application the card runs: "jupyterlab" (default); "vscode",
                     opened over SSH from desktop editors; or "kirocrew", a vscode
                     workspace that also runs a Kiro Crew gateway for the Kiro Crew
                     desktop app. A vscode or kirocrew card a pool lists builds the
                     VS Code image and turns on remote access (restarting the operator
                     and the auth middleware once); neither has idle shutdown yet, so
                     idle_minutes is refused with them
      access       - who uses the card's workspaces, pinned on every workspace:
                     "private" (default) - only the owner opens and manages them,
                     and they run as the owner;
                     "shared" - every member of the namespace opens and manages them,
                     and they run as the namespace (not offered with app = "vscode"
                     or "kirocrew")
      volumes      - comma-separated volumes the card mounts, as "<type>-<name>"
                     (at ~/<default_mount_point>) or "<type>-<name>:<mount_point>"
                     (at ~/<mount_point>), where <type> is efs, s3files or fsx
                     and <name> a volume of workspace_volumes_<type>, or <type> is
                     s3own (workspace_volumes_s3_owned) or s3ext
                     (workspace_volumes_s3_external), mounted read-only; a shared
                     card cannot mount a volume with sharing = "user"
      gpus         - nvidia.com/gpu count the template pins (e.g. "1");
                     requires cpu and memory, and only accelerator pools may
                     offer the card
      cpu          - pinned cpu request/limit/bounds (e.g. "22"); set with memory
      memory       - pinned memory request/limit/bounds (e.g. "200Gi"); set with cpu
      idle_minutes - idle-shutdown default in minutes (defaults to
                     workspaces_idle_shutdown_timeout_default)
      display_name - UI card title (defaults to the name)
      description  - UI card description (defaults to a generic line)
    A card without cpu and memory lets users size their workspaces within its app's
    bounds (JupyterLab: 100m-8 cpu, 256Mi-32Gi memory; VS Code: 100m-8 cpu,
    2Gi-32Gi memory; Kiro Crew: 100m-8 cpu, 4Gi-32Gi memory); a card with them pins
    one size. Cards with gpus must set both. The home volume of a workspace starts at
    1Gi, and at 5Gi on a Kiro Crew card, which installs Kiro Crew there.
    Removing a card a live workspace uses fails the plan.
    Example:
      workspace_templates = [
        { name = "jupyterlab", alias = "jupyterlab", display_name = "JupyterLab", volumes = "efs-team,efs-home" },
        { name = "team-shared", alias = "jupyterlab-shared", access = "shared", display_name = "Team JupyterLab", volumes = "efs-team" },
        { name = "vscode", alias = "vscode", app = "vscode", display_name = "VS Code", volumes = "efs-home" },
        { name = "jupyterlab-gpu-p", gpus = "1", cpu = "22", memory = "200Gi", idle_minutes = "30", volumes = "efs-team:data" },
      ]
      workspace_nodepools = [
        { name = "workspace-cpu", instance_families = "c6i,m6i,r6i", disk_size_gb = "50", max_cpu = "512", max_memory = "2048Gi",
          templates = "jupyterlab" },
        { name = "workspace-gpu-p", instance_families = "p4d,p5,p5en", disk_size_gb = "200",
          max_cpu = "384", max_memory = "3000Gi", accelerator = "nvidia", templates = "jupyterlab-gpu-p" },
      ]
  EOT
  type        = list(map(string))

  validation {
    # Rendered as the WorkspaceTemplate metadata.name.
    condition = alltrue([
      for t in var.workspace_templates :
      can(regex("^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$", lookup(t, "name", "")))
    ])
    error_message = "Each workspace_templates entry must set name to a valid Kubernetes resource name (lowercase alphanumeric and dashes, max 63 chars)."
  }

  validation {
    condition     = length(distinct([for t in var.workspace_templates : lookup(t, "name", "")])) == length(var.workspace_templates)
    error_message = "workspace_templates names must be unique."
  }


  validation {
    condition = alltrue([
      for t in var.workspace_templates :
      length(setsubtract(keys(t), ["name", "alias", "app", "access", "volumes", "gpus", "cpu", "memory", "idle_minutes", "display_name", "description"])) == 0
    ])
    error_message = "Each workspace_templates entry may only set the keys name, alias, app, access, volumes, gpus, cpu, memory, idle_minutes, display_name and description."
  }

  validation {
    # Each reference: <type>-<volume name>, optionally :<mount point>. Whether the
    # volume exists and whether the card may mount it is checked at plan time.
    condition = alltrue(flatten([
      for t in var.workspace_templates : [
        for raw in split(",", lookup(t, "volumes", "")) :
        can(regex("^(efs|s3files|fsx|s3own|s3ext)-[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?(:\\.?[a-zA-Z0-9_-]+)?$", trimspace(raw))) if trimspace(raw) != ""
      ]
    ]))
    error_message = "Each workspace_templates volumes reference must read <type>-<volume name> or <type>-<volume name>:<mount point>, where <type> is efs, s3files, fsx, s3own or s3ext and the mount point is a directory name under the home directory (letters, digits, _ and -, optionally after a leading dot)."
  }

  validation {
    condition = alltrue([
      for t in var.workspace_templates : contains(["jupyterlab", "vscode", "kirocrew"], lookup(t, "app", "jupyterlab"))
    ])
    error_message = "Each workspace_templates app, when set, must be \"jupyterlab\", \"vscode\" or \"kirocrew\"."
  }

  validation {
    condition = alltrue([
      for t in var.workspace_templates : contains(["private", "shared"], lookup(t, "access", "private"))
    ])
    error_message = "Each workspace_templates access, when set, must be \"private\" or \"shared\"."
  }

  validation {
    # A shared VS Code workspace would let every namespace member in over SSH as one
    # identity; not offered until that model is designed. A Kiro Crew gateway also holds
    # its owner's model sign-in.
    condition = alltrue([
      for t in var.workspace_templates : !contains(["vscode", "kirocrew"], lookup(t, "app", "jupyterlab")) || lookup(t, "access", "private") == "private"
    ])
    error_message = "workspace_templates configs with app = \"vscode\" or \"kirocrew\" cannot set access = \"shared\": VS Code and Kiro Crew workspaces are private only."
  }

  validation {
    # VS Code and Kiro Crew workspaces report no activity the operator can read yet, so a
    # timeout would never fire.
    condition = alltrue([
      for t in var.workspace_templates : !contains(["vscode", "kirocrew"], lookup(t, "app", "jupyterlab")) || !contains(keys(t), "idle_minutes")
    ])
    error_message = "workspace_templates configs with app = \"vscode\" or \"kirocrew\" cannot set idle_minutes: VS Code and Kiro Crew workspaces have no idle shutdown yet."
  }

  validation {
    condition = alltrue([
      for t in var.workspace_templates :
      !contains(keys(t), "gpus") || can(regex("^[1-9][0-9]*$", t["gpus"]))
    ])
    error_message = "Each workspace_templates gpus, when set, must be a positive integer string."
  }

  validation {
    condition = alltrue([
      for t in var.workspace_templates :
      !contains(keys(t), "idle_minutes") || can(regex("^[1-9][0-9]*$", t["idle_minutes"]))
    ])
    error_message = "Each workspace_templates idle_minutes, when set, must be a positive integer string."
  }

  validation {
    # No hardware-agnostic default exists for a GPU card's pinned shape: the
    # right values depend on the pool's instance families (allocatable of the
    # smallest size).
    condition = alltrue([
      for t in var.workspace_templates :
      !contains(keys(t), "gpus") || (contains(keys(t), "cpu") && contains(keys(t), "memory"))
    ])
    error_message = "A workspace_templates entry with gpus must also set cpu and memory."
  }

  validation {
    condition = alltrue([
      for t in var.workspace_templates :
      contains(keys(t), "cpu") == contains(keys(t), "memory")
    ])
    error_message = "workspace_templates cpu and memory must be set together."
  }
}

variable "enable_shared_workspaces" {
  description = <<-EOT
    Whether to offer the shared JupyterLab card, whose workspaces every member of the namespace opens and manages.

    When true, the template adds the workspace_templates card with alias
    jupyterlab-shared to the workspace_nodepools entry with alias cpu, and the
    jupyterlab-gpu-shared one to the entry with alias gpu (enable_default_gpu_pool). Shared workspaces pin the Public
    access and ownership types and run as the namespace. The single default namespace
    offers the card when no namespaces are declared; otherwise a workspace_namespaces
    entry offers it by listing it in templates. Requires the jupyterlab-shared alias,
    and jupyterlab-gpu-shared with enable_default_gpu_pool (the preset declares both).

    The flag only adds: a pool listing the card offers it with the flag off. Delete the
    shared workspaces before turning it off, since a template a live workspace uses
    cannot be removed.

    Recommended: true
  EOT
  type        = bool
}

variable "enable_default_vscode_app" {
  description = <<-EOT
    Whether to offer the VS Code card, opened over SSH from desktop editors.

    When true, the template adds the workspace_templates card with alias vscode to the
    workspace_nodepools entry with alias cpu, and the vscode-gpu one to the entry with
    alias gpu (enable_default_gpu_pool). A VS Code card a pool lists builds the vscode
    workspace image, copies the ws-proxy sidecar image into ECR and turns on remote
    access: each VS Code workspace runs an SSH server on its pod's loopback interface
    and a sidecar that relays the SSH stream from the HTTPS ingress to it; the operator
    signs a short-lived token per connection and the auth middleware verifies it. Users
    connect from their machine with the kubectl-workspace plugin:
    https://github.com/jupyter-infra/kubectl-workspace
    The single default namespace offers the card when no namespaces are declared;
    otherwise a workspace_namespaces entry offers it by listing it in templates.
    Requires the vscode alias, and vscode-gpu with enable_default_gpu_pool (the preset
    declares both).

    The flag only adds: a pool listing a VS Code card turns remote access on with the
    flag off. Turning it on restarts the operator and the auth middleware once, unless
    remote access is already on; running workspaces keep running. Delete the VS Code
    workspaces before turning it off, since a template a live workspace uses cannot be
    removed.

    Recommended: false
  EOT
  type        = bool
}

variable "enable_default_kirocrew_app" {
  description = <<-EOT
    Whether to offer the Kiro Crew card, whose workspaces run a Kiro Crew gateway for the Kiro Crew desktop app.

    When true, the template adds the workspace_templates card with alias kirocrew to the
    workspace_nodepools entry with alias cpu. A Kiro Crew workspace is a VS Code
    workspace that also runs the Kiro Crew gateway, the server that runs Kiro Crew's
    agents and keeps their sessions (https://github.com/kirodotdev/KiroCrew): it runs
    the vscode workspace image and needs remote access, both of which a Kiro Crew card
    a pool lists turns on as a VS Code card does (see enable_default_vscode_app). The
    gateway listens on the pod's loopback interface only; the Kiro Crew desktop app
    reaches it through the workspace's SSH connection, as a remote crew.

    Kiro Crew is not part of the image: a workspace's first start downloads the release
    the image pins onto its home volume, with Kiro Crew's own installer, which verifies
    the release's signature, so workspaces need internet access. Each user signs in to
    Kiro in the workspace's dashboard; the sign-in stays on the workspace's volume.

    The single default namespace offers the card when no namespaces are declared;
    otherwise a workspace_namespaces entry offers it by listing it in templates.
    Requires the kirocrew alias (the preset declares it).

    The flag only adds: a pool listing a Kiro Crew card offers it with the flag off.
    Turning it on restarts the operator and the auth middleware once, unless remote
    access is already on; running workspaces keep running. Delete the Kiro Crew
    workspaces before turning it off, since a template a live workspace uses cannot be
    removed.

    Recommended: false
  EOT
  type        = bool
}

variable "enable_default_gpu_pool" {
  description = <<-EOT
    Whether to deploy the GPU pool: the workspace_nodepools entry with alias gpu.

    When true, the template deploys that entry (the preset's: G-family instances,
    with the NVIDIA device plugin) and adds to it the workspace_templates card with
    alias jupyterlab-gpu, the jupyterlab-gpu-shared one with enable_shared_workspaces
    and the vscode-gpu one with enable_default_vscode_app; each alias the flag needs
    must be set (the preset's cards pin gpus = "1", cpu = "3", memory = "12Gi", which
    fits the smallest G-family size). When false, the entry is dormant. Accelerator
    entries without an alias are deployed either way. Delete GPU workspaces before
    turning this off: disabling removes the pool their cards need.

    First GPU use on an AWS account without prior GPU usage requires raising
    the "Running On-Demand G and VT instances" service quota (defaults to 0).

    Recommended: false
  EOT
  type        = bool
}

variable "nvidia_device_plugin_version" {
  description = <<-EOT
    Helm chart version of the NVIDIA device plugin.

    The template installs it when any workspace_nodepools entry sets
    accelerator = "nvidia" (the preset's gpu pool does, with enable_default_gpu_pool).

    Refer to: https://github.com/NVIDIA/k8s-device-plugin/releases

    Recommended: 0.20.2
  EOT
  type        = string
}

variable "routing_instance_categories" {
  description = <<-EOT
    EC2 instance categories (karpenter.k8s.aws/instance-category) for routing nodes.

    Combined with routing_instance_generation_min to select instances automatically
    across generations.

    Recommended: ["c", "m"]
  EOT
  type        = list(string)
}

variable "routing_instance_generation_min" {
  description = <<-EOT
    Minimum EC2 instance generation (exclusive) for routing nodes.

    Recommended: "6"
  EOT
  type        = string
}

variable "routing_disk_size_gb" {
  description = <<-EOT
    Root disk size in GiB for routing Karpenter-provisioned nodes.

    Recommended: 50
  EOT
  type        = number

  validation {
    condition     = var.routing_disk_size_gb >= 20 && var.routing_disk_size_gb <= 16384
    error_message = "routing_disk_size_gb must be between 20 and 16384."
  }
}

variable "node_expire_after" {
  description = <<-EOT
    Duration after which Karpenter-provisioned nodes are force-rotated.

    Periodic rotation prevents config drift on long-running nodes. Karpenter
    respects pod disruption budgets during rotation — running workspaces are
    not evicted until a replacement node is ready.

    Recommended: "504h" (21 days)
  EOT
  type        = string
}

variable "workspace_namespaces" {
  description = <<-EOT
    Workspace namespaces with allow-listed GitHub teams. Keys: name, teams, templates, bedrock, gid.

    Leave empty to use a single namespace: every workspace lives in "default",
    every team in oauth_allowed_teams may create workspaces there, and it offers
    every workspace_templates card.

    Pass a list to isolate teams: each entry creates a namespace (or adopts the built-in
    "default"), and only its listed teams may create, manage and access workspaces in it.
    No namespace grants every allowlisted team; list "default" with its teams explicitly
    to keep using it. The first entry is the default namespace of the web app and
    of the <jd server> commands.

    Removing or renaming a namespace deletes all resources in it, including workspaces.
    In order to prevent accidental data loss, a guard prevents removing a namespace with
    an active workspace. Removing a team from a namespace with workspaces only warns:
    the workspaces stay, but their owners in that team lose access to them.

    Required keys per entry (all strings):
      name      - Kubernetes namespace (e.g. "team-ml"); unique across entries; must not
                  start with "kube-" or "jupyter-k8s-", nor name a namespace a platform
                  component uses ("karpenter", "keda", "monitoring", or the
                  workspace_*_namespace values)
      teams     - comma-separated GitHub teams in 'org:team' format
                  (e.g. "my-org:ml,my-org:research"); each team must appear in
                  oauth_allowed_teams
    Optional keys per entry (all strings):
      templates - comma-separated workspace_templates cards offered in this
                  namespace on top of the default card (alias jupyterlab),
                  which every namespace offers
      bedrock   - "false" to withhold Bedrock credentials from this namespace's
                  workspaces when workspace_bedrock_enabled is true (default "true")
      gid       - the namespace's POSIX group id, which owns its shared files and
                  under which its shared workspaces run; in [1000, 1048575] or
                  [1343225856, 2147483647]. Defaults to a hash of the name; set it
                  only to resolve a collision, before the namespace's first
                  workspace: the gid of a namespace never changes

    Example:
      workspace_namespaces = [
        { name = "default", teams = "my-org:platform" },
        { name = "team-ml", teams = "my-org:ml,my-org:research", templates = "jupyterlab-shared,jupyterlab-gpu" },
        { name = "guests", teams = "my-org:guests", bedrock = "false" },
      ]
  EOT
  type        = list(map(string))

  validation {
    condition = alltrue([
      for e in var.workspace_namespaces :
      length(setsubtract(keys(e), ["name", "teams", "templates", "bedrock", "gid"])) == 0
    ])
    error_message = "Each workspace_namespaces entry may only set the keys name, teams, templates, bedrock and gid."
  }

  validation {
    # The ranges the operator leaves to the deployer: below are reserved ids, between
    # are the user uids it allocates.
    condition = alltrue([
      for e in var.workspace_namespaces : !contains(keys(e), "gid") || (
        # Terraform does not short-circuit: a non-numeric gid reads as -1, not an error.
        can(regex("^[0-9]{4,10}$", e["gid"])) && (
          (try(tonumber(e["gid"]), -1) >= 1000 && try(tonumber(e["gid"]), -1) <= 1048575 && try(tonumber(e["gid"]), -1) != 65534) ||
          (try(tonumber(e["gid"]), -1) >= 1343225856 && try(tonumber(e["gid"]), -1) <= 2147483647)
        )
      )
    ])
    error_message = "workspace_namespaces gid must be an integer in [1000, 1048575] (65534 excluded) or [1343225856, 2147483647]."
  }

  validation {
    condition = alltrue([
      for e in var.workspace_namespaces : contains(["true", "false"], lookup(e, "bedrock", "true"))
    ])
    error_message = "workspace_namespaces bedrock must be \"true\" or \"false\"."
  }

  validation {
    condition = alltrue([
      for e in var.workspace_namespaces :
      can(regex("^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$", lookup(e, "name", "")))
    ])
    error_message = "Each workspace_namespaces entry must set name to a valid Kubernetes namespace (lowercase letters, digits, hyphens; 2-63 characters)."
  }

  validation {
    condition = alltrue([
      for e in var.workspace_namespaces :
      !startswith(lookup(e, "name", ""), "kube-") && !startswith(lookup(e, "name", ""), "jupyter-k8s-")
    ])
    error_message = "workspace_namespaces names must not start with \"kube-\" or \"jupyter-k8s-\", which are reserved for the cluster and the platform."
  }

  validation {
    condition     = length(distinct([for e in var.workspace_namespaces : lookup(e, "name", "")])) == length(var.workspace_namespaces)
    error_message = "workspace_namespaces names must be unique."
  }

  validation {
    condition = alltrue([
      for e in var.workspace_namespaces :
      length([for raw in split(",", lookup(e, "teams", "")) : raw if trimspace(raw) != ""]) > 0
    ])
    error_message = "Each workspace_namespaces entry must list at least one team in teams."
  }

  validation {
    condition = alltrue(flatten([
      for e in var.workspace_namespaces : [
        for raw in split(",", lookup(e, "teams", "")) :
        can(regex("^[^:\\s]+:[^:\\s]+$", trimspace(raw))) if trimspace(raw) != ""
      ]
    ]))
    error_message = "Each team in workspace_namespaces teams must be in 'org:team' format."
  }
}

variable "admin_role_names" {
  description = <<-EOT
    IAM role names to grant EKS cluster admin and workspace admin permissions.

    The caller's own IAM role is always included automatically. However, you
    should explicitly list every role that may run <jd config> or <jd up>
    (e.g. your Admin role, CI/CD roles). This ensures switching between callers
    produces no Terraform state diff.

    Pass the bare role name only (e.g. "Admin"), not the path. IAM role
    names are unique per AWS account regardless of path, so the name alone is
    sufficient to identify the role.

    Each role gets the AmazonEKSClusterAdminPolicy and the 'cluster-workspace-admin'
    Kubernetes group, which allows managing all workspaces regardless of ownership.

    Example: ["Admin", "DeployRole"]
  EOT
  type        = list(string)

  validation {
    condition     = alltrue([for name in var.admin_role_names : can(regex("^[a-zA-Z0-9_+=,.@-]+$", name))])
    error_message = "Each entry must be a bare IAM role name (e.g. 'Admin' or 'DeployRole'). Do not include the path."
  }
}

variable "admin_user_names" {
  description = <<-EOT
    IAM user names to grant EKS cluster admin and workspace admin permissions.

    The caller's own IAM user is always included automatically. However, you
    should explicitly list every user that may run <jd config> or <jd up>
    (e.g. your Admin user, shared users). This ensures switching between callers
    produces no Terraform state diff.

    Each user gets the AmazonEKSClusterAdminPolicy and the 'cluster-workspace-admin'
    Kubernetes group, which allows managing all workspaces regardless of ownership.

    Example: ["Admin"]
  EOT
  type        = list(string)

  validation {
    condition     = alltrue([for name in var.admin_user_names : can(regex("^[a-zA-Z0-9/_+=,.@-]+$", name))])
    error_message = "Each entry must be a valid IAM user name (e.g. 'Admin' or 'my-user')."
  }
}

variable "cluster_log_retention_days" {
  description = <<-EOT
    The number of days to retain EKS cluster CloudWatch logs.

    Recommended: 30
  EOT
  type        = number

  validation {
    condition     = var.cluster_log_retention_days >= 1 && var.cluster_log_retention_days <= 3650
    error_message = "cluster_log_retention_days must be between 1 and 3650."
  }
}

variable "custom_tags" {
  description = <<-EOT
    Tags added to all the AWS resources this template creates in your AWS account.

    This template adds default tags in addition to optional tags you specify here.

    Example: { MyKey = "MyValue" }

    Recommended: {}
  EOT
  type        = map(string)

  validation {
    condition     = alltrue([for k, v in var.custom_tags : !startswith(k, "aws:")])
    error_message = "Tag keys must not start with 'aws:' (reserved prefix)."
  }

  validation {
    condition     = alltrue([for k, v in var.custom_tags : length(k) >= 1 && length(k) <= 128])
    error_message = "Tag keys must be between 1 and 128 characters."
  }

  validation {
    condition     = alltrue([for k, v in var.custom_tags : length(v) <= 256])
    error_message = "Tag values must not exceed 256 characters."
  }

  validation {
    # Narrower than AWS, which also allows "=" in keys: see the next rule.
    condition     = alltrue([for k, v in var.custom_tags : can(regex("^[\\w\\s_.:/+\\-@]+$", k))])
    error_message = "Tag keys may only contain Unicode letters, digits, whitespace, and _.:/+-@"
  }

  # The NLB tag annotation and the EBS CSI driver's extra-tags flag both encode tags as
  # "k1=v1,k2=v2", so either separator inside a key or value would split it into wrong tags.
  validation {
    condition     = alltrue([for v in values(var.custom_tags) : !strcontains(v, "=") && !strcontains(v, ",")])
    error_message = "Tag values must not contain '=' or ','."
  }
}

variable "workspace_operator_namespace" {
  description = <<-EOT
    The Kubernetes namespace for the workspace operator (jupyter-k8s).

    Recommended: jupyter-k8s-system
  EOT
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$", var.workspace_operator_namespace))
    error_message = "workspace_operator_namespace must be a valid Kubernetes namespace (lowercase letters, digits, hyphens; 2-63 characters; cannot start or end with a hyphen)."
  }
}

variable "workspace_shared_namespace" {
  description = <<-EOT
    The Kubernetes namespace for shared workspace resources (templates and access strategies).

    This namespace is separate from the operator and router namespaces.
    Resources here can be referenced cross-namespace by any workspace.

    Recommended: jupyter-k8s-shared
  EOT
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$", var.workspace_shared_namespace))
    error_message = "workspace_shared_namespace must be a valid Kubernetes namespace (lowercase letters, digits, hyphens; 2-63 characters; cannot start or end with a hyphen)."
  }
}

variable "workspace_router_namespace" {
  description = <<-EOT
    The Kubernetes namespace for the router layer components (traefik, dex, oauth2-proxy, authmiddleware).

    Recommended: jupyter-k8s-router
  EOT
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,61}[a-z0-9]$", var.workspace_router_namespace))
    error_message = "workspace_router_namespace must be a valid Kubernetes namespace (lowercase letters, digits, hyphens; 2-63 characters; cannot start or end with a hyphen)."
  }
}

variable "workspace_operator_chart_oci" {
  description = <<-EOT
    The full OCI reference for the workspace operator Helm chart.

    Override this to test against a staging registry.

    Recommended: oci://ghcr.io/jupyter-infra/charts/jupyter-k8s
  EOT
  type        = string
}

variable "workspace_operator_chart_version" {
  description = <<-EOT
    The version of the jupyter-k8s Helm chart to install.

    Refer to: https://github.com/jupyter-infra/jupyter-k8s/releases

    Example: 0.1.0
  EOT
  type        = string
}

variable "workspace_router_chart_oci" {
  description = <<-EOT
    The full OCI reference for the workspace router Helm chart (OIDC authentication).

    Override this to test against a staging registry.

    Recommended: oci://ghcr.io/jupyter-infra/charts/jupyter-k8s-aws-oidc
  EOT
  type        = string
}

variable "workspace_router_chart_version" {
  description = <<-EOT
    The version of the jupyter-k8s-aws-oidc Helm chart to install.

    Refer to: https://github.com/jupyter-infra/jupyter-k8s-aws/releases

    Example: 0.1.0
  EOT
  type        = string
}

variable "traefik_crd_chart_version" {
  description = <<-EOT
    The version of the Traefik CRDs Helm chart to install.

    The CRDs must be compatible with the workspace router chart version.
    Refer to: https://github.com/traefik/traefik-helm-chart/releases

    Recommended: 1.15.0
  EOT
  type        = string
}

variable "cluster_autoscaler_chart_version" {
  description = <<-EOT
    The version of the cluster-autoscaler Helm chart to install.

    Cluster Autoscaler scales the managed node groups within their min/max on pending
    pods. The chart version is decoupled from the controller image tag, which tracks
    the cluster's Kubernetes minor version.
    Refer to: https://github.com/kubernetes/autoscaler/releases

    Recommended: 9.61.0
  EOT
  type        = string
}

variable "enable_component_logging" {
  description = <<-EOT
    Whether to ship platform component and workspace pod logs to CloudWatch Logs.

    When true, a Fluent Bit DaemonSet tails pod logs and ships them to CloudWatch under
    log groups prefixed with /jupyter-deploy/<deployment-id>/. Platform components
    (router + operator namespaces) and workspace pods are shipped; other namespaces are not.

    NOTE: workspace pods are user workloads — enabling this ships their stdout/stderr to
    your AWS account. The Authorization header is redacted from Traefik access logs.

    Recommended: true
  EOT
  type        = bool
}

variable "component_log_retention_days" {
  description = <<-EOT
    Retention in days for the components, workspaces and image builds logs.

    Applies to their CloudWatch log groups.

    This is distinct from cluster_log_retention_days, which controls the EKS
    control-plane logs. The component and workspace log groups exist only when
    enable_component_logging is true; the image build log group always does.

    Recommended: 7
  EOT
  type        = number

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.component_log_retention_days)
    error_message = "component_log_retention_days must be a CloudWatch retention period: 1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288 or 3653."
  }
}

variable "fluentbit_chart_version" {
  description = <<-EOT
    The version of the aws-for-fluent-bit Helm chart to install for component logging.

    Only used when enable_component_logging is true.
    Refer to: https://github.com/aws/eks-charts/tree/master/stable/aws-for-fluent-bit

    Recommended: 0.2.1
  EOT
  type        = string
}

variable "workspaces_idle_shutdown_enabled" {
  description = <<-EOT
    Whether to enable automatic idle shutdown for workspaces.

    When enabled, workspaces that remain idle (no HTTP activity) for
    the configured timeout are automatically stopped.

    Recommended: true
  EOT
  type        = bool
}

variable "workspaces_idle_shutdown_timeout_default" {
  description = <<-EOT
    The default number of minutes a workspace can remain idle before auto-shutdown.

    Users can override this per-workspace up to the max bound.
    Only applies when workspaces_idle_shutdown_enabled is true.

    Recommended: 60
  EOT
  type        = number

  validation {
    condition     = var.workspaces_idle_shutdown_timeout_default >= 5 && var.workspaces_idle_shutdown_timeout_default <= 1440
    error_message = "workspaces_idle_shutdown_timeout_default must be between 5 and 1440 minutes (24 hours)."
  }
}

variable "workspaces_idle_shutdown_timeout_max" {
  description = <<-EOT
    The maximum number of minutes a user can set for idle shutdown on their workspace.

    Acts as an admin guardrail to limit cost exposure.
    Only applies when workspaces_idle_shutdown_enabled is true.

    Recommended: 480
  EOT
  type        = number

  validation {
    condition     = var.workspaces_idle_shutdown_timeout_max >= 15 && var.workspaces_idle_shutdown_timeout_max <= 1440
    error_message = "workspaces_idle_shutdown_timeout_max must be between 15 and 1440 minutes (24 hours)."
  }
}

variable "workspaces_idle_shutdown_timeout_min" {
  description = <<-EOT
    The minimum number of minutes a user can set for idle shutdown on their workspace.

    Advanced: lower values mainly serve testing; production deployments should keep
    the default to avoid stopping workspaces during short pauses. Do not set this
    below the operator's idle check interval (5m by default): the floor is de-facto
    bound by the polling cadence, so a smaller value cannot make shutdown fire sooner.
    Only applies when workspaces_idle_shutdown_enabled is true.

    Recommended: 15
  EOT
  type        = number

  # The lower bound is intentionally 1, not the 5m poll interval: E2E idle-shutdown
  # tests set this to 1 (paired with a sped-up operator check interval) so an idle
  # workspace stops in ~1 minute instead of 15. Keep this as bounds-only validation.
  validation {
    condition     = var.workspaces_idle_shutdown_timeout_min >= 1 && var.workspaces_idle_shutdown_timeout_min <= 1440
    error_message = "workspaces_idle_shutdown_timeout_min must be between 1 and 1440 minutes (24 hours)."
  }
}

variable "workspace_app_jupyterlab_use" {
  description = <<-EOT
    Whether to build and deploy the JupyterLab workspace application image.

    When enabled, the template creates an ECR repository and a CodeBuild
    project that builds the image from applications/jupyterlab/.

    Recommended: true
  EOT
  type        = bool
}

variable "workspace_app_jupyterlab_app_type" {
  description = <<-EOT
    The application type identifier for the JupyterLab workspace template.

    Maps to the 'appType' field in the WorkspaceTemplate CRD, used by
    the operator to identify what kind of application this template provides.

    Recommended: jupyterlab
  EOT
  type        = string
}

variable "workspace_app_jupyterlab_image_name" {
  description = <<-EOT
    The ECR repository name for the JupyterLab workspace image.

    Changing this value creates a new ECR repository. The default,
    'jupyterlab-v<template version>', follows each template release, so an
    upgrade builds into a new repo while previous images stay available for
    running workspaces.

    Example: jupyterlab-v0.5.1
  EOT
  type        = string
}

variable "workspace_app_jupyterlab_image_build" {
  description = <<-EOT
    The build tag for the JupyterLab workspace image.

    Increment this to trigger a rebuild of the same application version
    (e.g. to pick up dependency updates or Dockerfile changes).

    Example: v1
  EOT
  type        = string
}

variable "workspace_app_claude_code_version" {
  description = <<-EOT
    The Claude Code version installed in the JupyterLab workspace image.

    Changing it rebuilds the image; workspaces pick up the new build on their
    next start once you also increment workspace_app_jupyterlab_image_build.

    Example: 2.1.302
  EOT
  type        = string

  validation {
    condition     = can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+$", var.workspace_app_claude_code_version))
    error_message = "workspace_app_claude_code_version must be an exact version (e.g. 2.1.302)."
  }
}

variable "workspace_app_codex_version" {
  description = <<-EOT
    The Codex CLI version installed in the JupyterLab workspace image.

    Changing it rebuilds the image; workspaces pick up the new build on their
    next start once you also increment workspace_app_jupyterlab_image_build.

    Example: 0.163.0
  EOT
  type        = string

  validation {
    condition     = can(regex("^[0-9]+\\.[0-9]+\\.[0-9]+$", var.workspace_app_codex_version))
    error_message = "workspace_app_codex_version must be an exact version (e.g. 0.163.0)."
  }
}

variable "workspace_app_vscode_image_name" {
  description = <<-EOT
    The ECR repository name for the VS Code workspace image.

    Changing this value creates a new ECR repository. The default,
    'vscode-v<template version>', follows each template release, so an
    upgrade builds into a new repo while previous images stay available for
    running workspaces. Used when a workspace_templates card has app = "vscode"
    or "kirocrew".

    Example: vscode-v0.5.1
  EOT
  type        = string
}

variable "workspace_app_vscode_image_build" {
  description = <<-EOT
    The build tag for the VS Code workspace image.

    Increment this to trigger a rebuild of the same application version
    (e.g. to pick up dependency updates or Dockerfile changes).

    Example: v1
  EOT
  type        = string
}

variable "workspace_app_ws_proxy_image_name" {
  description = <<-EOT
    The ECR repository name for the ws-proxy sidecar copy.

    VS Code and Kiro Crew workspace pods run the sidecar beside the workspace
    container. Changing this value creates a new ECR repository. The default,
    'ws-proxy-v<template version>', follows each template release like the
    workspace image names. Used when a workspace_templates card has
    app = "vscode" or "kirocrew".

    Example: ws-proxy-v0.5.1
  EOT
  type        = string
}

variable "workspace_app_ws_proxy_image_build" {
  description = <<-EOT
    The build tag for the ws-proxy sidecar copy.

    Increment this to copy the image again under a new tag; the copy is also
    refreshed when a template release changes the pinned sidecar digest.

    Example: v1
  EOT
  type        = string
}

variable "workspace_bedrock_enabled" {
  description = <<-EOT
    Whether workspaces get AWS credentials to call Amazon Bedrock.

    Claude Code and Codex then work out of the box in a workspace terminal.

    When enabled, each workspace namespace gets its own IAM role, limited to
    Bedrock inference on the models matching workspace_bedrock_model_patterns,
    and bound to the namespace's workspace service account via EKS Pod Identity.
    A workspace_namespaces entry may opt its namespace out with bedrock = "false".

    Bedrock enables a model on its first invocation in the account, which takes AWS
    Marketplace permissions the workspace roles do not have: invoke each model once as
    an admin (e.g. in the Bedrock console playground) before users do. Anthropic models
    also require the one-time first-time-use form.
    Workspaces pick up a change on their next start.

    Recommended: true
  EOT
  type        = bool
}

variable "workspace_bedrock_inference_scope" {
  description = <<-EOT
    Where Bedrock may serve Claude requests from workspaces.

    "geo" uses the cross-region inference profiles of the deployment region's
    geography (e.g. us.anthropic.* in us-west-2): requests stay within that geography.
    "global" uses the global inference profiles (global.anthropic.*): more capacity,
    but requests may be served from any commercial region.

    Bedrock offers the OpenAI models through US and global inference profiles only:
    outside the US, Codex needs "global".

    Recommended: geo
  EOT
  type        = string

  validation {
    condition     = contains(["geo", "global"], var.workspace_bedrock_inference_scope)
    error_message = "workspace_bedrock_inference_scope must be \"geo\" or \"global\"."
  }
}

variable "workspace_bedrock_model_patterns" {
  description = <<-EOT
    Bedrock model IDs workspaces may invoke, as IAM wildcard patterns.

    Patterns omit the inference profile prefix (e.g. "anthropic.claude-sonnet-*").

    Covers both Claude Code (anthropic.*) and Codex (openai.*) models. Claude Code picks
    its default model per release, which the patterns must keep allowed; Codex uses the
    best model its release offers among the allowed ones the account can call.

    Example: ["anthropic.claude-*", "openai.gpt-*"]
  EOT
  type        = list(string)

  validation {
    condition     = length(var.workspace_bedrock_model_patterns) > 0
    error_message = "workspace_bedrock_model_patterns must list at least one pattern; disable workspace_bedrock_enabled to grant none."
  }

  validation {
    condition     = alltrue([for p in var.workspace_bedrock_model_patterns : can(regex("^[a-z0-9][a-z0-9.*:-]*$", p))])
    error_message = "workspace_bedrock_model_patterns entries must be model IDs or IAM wildcards (lowercase letters, digits, '.', '-', ':', '*'), without an inference profile prefix or ARN."
  }
}

variable "workspace_bedrock_codex_model_probe_enabled" {
  description = <<-EOT
    Whether the plan checks which OpenAI models the account can call, so Codex skips the others.

    When enabled and a workspace namespace has Bedrock, the plan calls every OpenAI inference
    profile workspace_bedrock_model_patterns allows once (a 16-token request) with the AWS
    CLI, as the identity running it. Codex then uses the best model its release offers among
    those that answered: a model without quota in the account is skipped. The result holds
    until the profiles, the patterns, the inference scope or workspace_app_codex_version
    change. The destroy preset disables it.

    Recommended: true
  EOT
  type        = bool
}

variable "workspace_volumes_efs" {
  description = <<-EOT
    EFS volumes workspaces mount, whose files outlive the workspaces. Keys: name, sharing, default_mount_point.

    The template creates one encrypted EFS file system in the cluster VPC when the
    list holds a volume, and none when it is empty. A workspace_templates card
    mounts a volume by listing "efs-<name>" in its volumes key; a namespace gets a
    volume only through the cards it offers. Files carry the uid of their author.
    Workspaces never act as root on the file system: only the admin_role_names and
    admin_user_names principals may, from outside the cluster.
    Required keys per entry (all strings):
      name                - volume name (e.g. "team"), referenced as "efs-<name>";
                            unique; lowercase letters, digits and -, max 32 chars
    Optional keys per entry (all strings):
      sharing             - who reads and writes the volume's files:
                            "namespace" (default) - one directory per namespace,
                            read-write for every member, the namespace's group on
                            every file;
                            "user" - one directory per user, the same in every
                            namespace, which no one else can list or open; a
                            shared card cannot mount it
      default_mount_point - directory under the home directory where cards mount
                            the volume (defaults to the name); letters, digits, _
                            and -, optionally after a leading dot (e.g. ".claude");
                            a card may override it with "efs-<name>:<mount point>"
    At most one volume per sharing mode, and a volume keeps its mode: declare a new
    name to change it. Removing a volume keeps its files on the file system, where an
    admin deletes them; removing the last one deletes the file system and every file
    on it, as does `jd down`. A guard refuses the plan while a workspace still mounts
    the volume. New workspaces mount a card's new volumes; existing ones keep theirs
    until an admin refills them (the plan warns, with the command).
    Example:
      workspace_volumes_efs = [
        { name = "team" },
        { name = "home", sharing = "user", default_mount_point = "private" },
      ]

    Recommended: []
  EOT
  type        = list(map(string))

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_efs : length(setsubtract(keys(v), ["name", "sharing", "default_mount_point"])) == 0
    ])
    error_message = "Each workspace_volumes_efs entry may only set the keys name, sharing and default_mount_point."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_efs : can(regex("^[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?$", lookup(v, "name", "")))
    ])
    error_message = "Each workspace_volumes_efs entry must set name: lowercase letters, digits and -, starting and ending with a letter or digit, max 32 chars."
  }

  validation {
    condition     = length(distinct([for v in var.workspace_volumes_efs : lookup(v, "name", "")])) == length(var.workspace_volumes_efs)
    error_message = "workspace_volumes_efs names must be unique."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_efs : contains(["namespace", "user"], lookup(v, "sharing", "namespace"))
    ])
    error_message = "Each workspace_volumes_efs sharing, when set, must be \"namespace\" or \"user\"."
  }

  validation {
    condition = alltrue([
      for mode in ["namespace", "user"] :
      length([for v in var.workspace_volumes_efs : v if lookup(v, "sharing", "namespace") == mode]) <= 1
    ])
    error_message = "workspace_volumes_efs holds at most one volume per sharing mode: one \"namespace\" and one \"user\" volume."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_efs :
      can(regex("^\\.?[a-zA-Z0-9_-]+$", lookup(v, "default_mount_point", lookup(v, "name", ""))))
    ])
    error_message = "Each workspace_volumes_efs default_mount_point must be a directory name under the home directory: letters, digits, _ and -, optionally after a leading dot."
  }
}

variable "workspace_volumes_s3files" {
  description = <<-EOT
    Amazon S3 Files volumes workspaces mount, whose files outlive the workspaces. Keys: name, sharing, default_mount_point.

    The template creates one S3 bucket (versioned, encrypted) and one S3 Files file
    system on it in the cluster VPC when the list holds a volume, and none when it is
    empty; the files are also objects of the bucket, synced within about a minute.
    A workspace_templates card mounts a volume by listing "s3files-<name>" in its
    volumes key; a namespace gets a volume only through the cards it offers. Files
    carry the uid of their author. Workspaces never act as root on the file system.
    S3 Files has no hard links. Removing the last volume deletes the file system and
    the bucket with every file in it, as does `jd down`.
    Required keys per entry (all strings):
      name                - volume name, unique; lowercase letters, digits and -,
                            max 32 chars
    Optional keys per entry (all strings):
      sharing             - "namespace" (default) or "user", as for
                            workspace_volumes_efs; a shared card cannot mount a
                            "user" volume
      default_mount_point - as for workspace_volumes_efs
    At most one volume per sharing mode, and a volume keeps its mode: declare a new
    name to change it.
    Example:
      workspace_volumes_s3files = [
        { name = "team" },
        { name = "home", sharing = "user", default_mount_point = "private" },
      ]

    Recommended: []
  EOT
  type        = list(map(string))

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3files : length(setsubtract(keys(v), ["name", "sharing", "default_mount_point"])) == 0
    ])
    error_message = "Each workspace_volumes_s3files entry may only set the keys name, sharing and default_mount_point."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3files : can(regex("^[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?$", lookup(v, "name", "")))
    ])
    error_message = "Each workspace_volumes_s3files entry must set name: lowercase letters, digits and -, starting and ending with a letter or digit, max 32 chars."
  }

  validation {
    condition     = length(distinct([for v in var.workspace_volumes_s3files : lookup(v, "name", "")])) == length(var.workspace_volumes_s3files)
    error_message = "workspace_volumes_s3files names must be unique."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3files : contains(["namespace", "user"], lookup(v, "sharing", "namespace"))
    ])
    error_message = "Each workspace_volumes_s3files sharing, when set, must be \"namespace\" or \"user\"."
  }

  validation {
    condition = alltrue([
      for mode in ["namespace", "user"] :
      length([for v in var.workspace_volumes_s3files : v if lookup(v, "sharing", "namespace") == mode]) <= 1
    ])
    error_message = "workspace_volumes_s3files holds at most one volume per sharing mode: one \"namespace\" and one \"user\" volume."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3files :
      can(regex("^\\.?[a-zA-Z0-9_-]+$", lookup(v, "default_mount_point", lookup(v, "name", ""))))
    ])
    error_message = "Each workspace_volumes_s3files default_mount_point must be a directory name under the home directory: letters, digits, _ and -, optionally after a leading dot."
  }
}

variable "workspace_volumes_fsx" {
  description = <<-EOT
    FSx for Lustre volumes workspaces mount, whose files outlive them. Keys: name, sharing, default_mount_point.

    The template creates one FSx for Lustre file system (PERSISTENT_2, in the first
    private subnet's availability zone; workspaces in other zones mount it across
    zones) when the list holds a volume, and none when it is empty.
    A workspace_templates card mounts a volume by listing "fsx-<name>" in its
    volumes key; a namespace gets a volume only through the cards it offers. Files
    carry the uid of their author. Workspaces never act as root on the file system.
    Sized by workspace_storage_fsx_size_gib and workspace_storage_fsx_throughput_mibps_per_tib.
    Lustre trusts the uid a client asserts: the cluster's admission controls, which
    pin each workspace's identity, are what keep a workspace from acting as another
    user. Removing the last volume deletes the file system, as does `jd down`; FSx
    keeps a final backup, until you delete it.
    Required keys per entry (all strings):
      name                - volume name, unique; lowercase letters, digits and -,
                            max 32 chars
    Optional keys per entry (all strings):
      sharing             - "namespace" (default) or "user", as for
                            workspace_volumes_efs; a shared card cannot mount a
                            "user" volume
      default_mount_point - as for workspace_volumes_efs
    At most one volume per sharing mode, and a volume keeps its mode: declare a new
    name to change it.
    Example:
      workspace_volumes_fsx = [
        { name = "team" },
        { name = "home", sharing = "user", default_mount_point = "private" },
      ]

    Recommended: []
  EOT
  type        = list(map(string))

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_fsx : length(setsubtract(keys(v), ["name", "sharing", "default_mount_point"])) == 0
    ])
    error_message = "Each workspace_volumes_fsx entry may only set the keys name, sharing and default_mount_point."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_fsx : can(regex("^[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?$", lookup(v, "name", "")))
    ])
    error_message = "Each workspace_volumes_fsx entry must set name: lowercase letters, digits and -, starting and ending with a letter or digit, max 32 chars."
  }

  validation {
    condition     = length(distinct([for v in var.workspace_volumes_fsx : lookup(v, "name", "")])) == length(var.workspace_volumes_fsx)
    error_message = "workspace_volumes_fsx names must be unique."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_fsx : contains(["namespace", "user"], lookup(v, "sharing", "namespace"))
    ])
    error_message = "Each workspace_volumes_fsx sharing, when set, must be \"namespace\" or \"user\"."
  }

  validation {
    condition = alltrue([
      for mode in ["namespace", "user"] :
      length([for v in var.workspace_volumes_fsx : v if lookup(v, "sharing", "namespace") == mode]) <= 1
    ])
    error_message = "workspace_volumes_fsx holds at most one volume per sharing mode: one \"namespace\" and one \"user\" volume."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_fsx :
      can(regex("^\\.?[a-zA-Z0-9_-]+$", lookup(v, "default_mount_point", lookup(v, "name", ""))))
    ])
    error_message = "Each workspace_volumes_fsx default_mount_point must be a directory name under the home directory: letters, digits, _ and -, optionally after a leading dot."
  }
}

variable "workspace_storage_fsx_size_gib" {
  description = <<-EOT
    Storage capacity of the FSx for Lustre file system, in GiB.

    1200, or a multiple of 2400. Only read while workspace_volumes_fsx holds a volume.
    It grows in place but never shrinks: a lower value replaces the file system and
    deletes its files, which workspace_shared_storage_termination_protection refuses.

    Recommended: 1200
  EOT
  type        = number

  validation {
    condition     = var.workspace_storage_fsx_size_gib == 1200 || (var.workspace_storage_fsx_size_gib >= 2400 && var.workspace_storage_fsx_size_gib % 2400 == 0)
    error_message = "workspace_storage_fsx_size_gib must be 1200 or a multiple of 2400."
  }
}

variable "workspace_storage_fsx_throughput_mibps_per_tib" {
  description = <<-EOT
    Throughput of the FSx for Lustre file system, in MiB/s per TiB of storage.

    One of 125, 250, 500 and 1000. Only read while workspace_volumes_fsx holds a volume.

    Recommended: 125
  EOT
  type        = number

  validation {
    condition     = contains([125, 250, 500, 1000], var.workspace_storage_fsx_throughput_mibps_per_tib)
    error_message = "workspace_storage_fsx_throughput_mibps_per_tib must be one of 125, 250, 500 and 1000."
  }
}

variable "workspace_volumes_s3_owned" {
  description = <<-EOT
    Buckets to mount on workspaces. Keys: name, bucket_name, bucket_prefix, keys_prefix, default_mount_point.

    Workspaces read the objects as files; nothing in a workspace writes to the
    bucket. Data reaches it out of band (pipelines, `aws s3 sync`), under the
    writer's own IAM identity; objects written that way show up in the workspaces
    within seconds. Not a POSIX file system: every file belongs to the deployment
    and is readable by the namespace's group. A workspace_templates card mounts a
    volume by listing "s3own-<name>" in its volumes key; every namespace whose cards
    mount it sees the same objects. Entries naming the same bucket_name or
    bucket_prefix share one bucket, and entries naming neither share the
    deployment's default bucket (encrypted with the aws/s3 KMS key, public access
    blocked). The workspace_s3_owned_bucket_names output lists the buckets.
    Removing the last entry of a bucket deletes it and every object in it, which
    workspace_shared_storage_termination_protection refuses; `jd down` deletes them.
    Required keys per entry (all strings):
      name                - volume name, referenced as "s3own-<name>"; unique;
                            lowercase letters, digits and -, max 32 chars
    Optional keys per entry (all strings):
      bucket_name         - exact name of the bucket (globally unique: the apply
                            fails if it is taken); exclusive with bucket_prefix
      bucket_prefix       - start of the bucket's name, completed with a unique
                            suffix; up to 37 chars
      keys_prefix         - mount only the objects under this key prefix, ending
                            with / (default: the whole bucket)
      default_mount_point - as for workspace_volumes_efs
    Two entries of one bucket must mount different keys_prefix. A volume keeps its
    bucket and keys_prefix: declare a new name to change them.
    Example:
      workspace_volumes_s3_owned = [
        { name = "models", bucket_prefix = "acme-ml-", keys_prefix = "models/" },
        { name = "features", bucket_prefix = "acme-ml-", keys_prefix = "features/" },
      ]

    Recommended: []
  EOT
  type        = list(map(string))

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned : length(setsubtract(keys(v), ["name", "bucket_name", "bucket_prefix", "keys_prefix", "default_mount_point"])) == 0
    ])
    error_message = "Each workspace_volumes_s3_owned entry may only set the keys name, bucket_name, bucket_prefix, keys_prefix and default_mount_point."
  }

  validation {
    condition     = length(var.workspace_volumes_s3_owned) <= 4
    error_message = "workspace_volumes_s3_owned holds at most 4 entries."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned : can(regex("^[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?$", lookup(v, "name", "")))
    ])
    error_message = "Each workspace_volumes_s3_owned entry must set name: lowercase letters, digits and -, starting and ending with a letter or digit, max 32 chars."
  }

  validation {
    condition     = length(distinct([for v in var.workspace_volumes_s3_owned : lookup(v, "name", "")])) == length(var.workspace_volumes_s3_owned)
    error_message = "workspace_volumes_s3_owned names must be unique."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned : !(contains(keys(v), "bucket_name") && contains(keys(v), "bucket_prefix"))
    ])
    error_message = "Each workspace_volumes_s3_owned entry may set bucket_name or bucket_prefix, not both."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned : !contains(keys(v), "bucket_name") || can(regex("^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$", lookup(v, "bucket_name", "")))
    ])
    error_message = "Each workspace_volumes_s3_owned bucket_name must be a valid S3 bucket name: 3 to 63 lowercase letters, digits and -, starting and ending with a letter or digit."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned : !contains(keys(v), "bucket_prefix") || can(regex("^[a-z0-9][a-z0-9-]{2,35}$", lookup(v, "bucket_prefix", "")))
    ])
    error_message = "Each workspace_volumes_s3_owned bucket_prefix must start a valid S3 bucket name: 3 to 36 lowercase letters, digits and -, starting with a letter or digit."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned : !contains(keys(v), "keys_prefix") || can(regex("^[a-zA-Z0-9!_.'()-][a-zA-Z0-9!_.'()/-]{0,254}/$", lookup(v, "keys_prefix", "")))
    ])
    error_message = "Each workspace_volumes_s3_owned keys_prefix must be a key prefix ending with /, without a leading /, of letters, digits and !_.'()-/ (no * or ?, which IAM reads as wildcards), max 256 chars."
  }

  validation {
    # The bucket an entry lands in: its bucket_name, its bucket_prefix, or the default one.
    condition = length(distinct([
      for v in var.workspace_volumes_s3_owned : "${lookup(v, "bucket_name", "")}|${lookup(v, "bucket_prefix", "")}|${lookup(v, "keys_prefix", "")}"
    ])) == length(var.workspace_volumes_s3_owned)
    error_message = "workspace_volumes_s3_owned entries of one bucket (same bucket_name, same bucket_prefix, or neither) must mount different keys_prefix."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_owned :
      can(regex("^\\.?[a-zA-Z0-9_-]+$", lookup(v, "default_mount_point", lookup(v, "name", ""))))
    ])
    error_message = "Each workspace_volumes_s3_owned default_mount_point must be a directory name under the home directory: letters, digits, _ and -, optionally after a leading dot."
  }
}

variable "workspace_volumes_s3_external" {
  description = <<-EOT
    Existing buckets to mount. Keys: name, bucket_name, aws_account_owner, keys_prefix, kms_key_arn, default_mount_point.

    The template never modifies the buckets: their policy, encryption and objects
    stay as they are. They must exist, in the cluster's region. `jd config` and
    `jd up` check each bucket as the identity running them, which needs s3:ListBucket.
    As for workspace_volumes_s3_owned, workspaces read the objects as files and never write
    them. A workspace_templates card mounts a volume by listing "s3ext-<name>" in its
    volumes key; every namespace whose cards mount it sees the same objects.
    Required keys per entry (all strings):
      name                - volume name, referenced as "s3ext-<name>"; unique;
                            lowercase letters, digits and -, max 32 chars
      bucket_name         - name of the existing bucket
    Optional keys per entry (all strings):
      aws_account_owner   - 12-digit ID of the account that owns the bucket
                            (default: the deploying account); a bucket another
                            account owns is refused, so a deleted name taken over
                            elsewhere is never read
      keys_prefix         - mount only the objects under this key prefix, ending
                            with / (default: the whole bucket)
      kms_key_arn         - ARN of the KMS key the objects are encrypted with, when
                            it is not the aws/s3 key; its key policy must let the
                            account's IAM policies grant kms:Decrypt
      default_mount_point - as for workspace_volumes_efs
    Two entries of one bucket must mount different keys_prefix. A volume keeps its
    bucket and keys_prefix: declare a new name to change them.
    Example:
      workspace_volumes_s3_external = [
        { name = "datasets", bucket_name = "acme-datasets", keys_prefix = "curated/" },
      ]

    Recommended: []
  EOT
  type        = list(map(string))

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external : length(setsubtract(keys(v), ["name", "bucket_name", "aws_account_owner", "keys_prefix", "kms_key_arn", "default_mount_point"])) == 0
    ])
    error_message = "Each workspace_volumes_s3_external entry may only set the keys name, bucket_name, aws_account_owner, keys_prefix, kms_key_arn and default_mount_point."
  }

  validation {
    condition     = length(var.workspace_volumes_s3_external) <= 4
    error_message = "workspace_volumes_s3_external holds at most 4 entries."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external : can(regex("^[a-z0-9]([-a-z0-9]{0,30}[a-z0-9])?$", lookup(v, "name", "")))
    ])
    error_message = "Each workspace_volumes_s3_external entry must set name: lowercase letters, digits and -, starting and ending with a letter or digit, max 32 chars."
  }

  validation {
    condition     = length(distinct([for v in var.workspace_volumes_s3_external : lookup(v, "name", "")])) == length(var.workspace_volumes_s3_external)
    error_message = "workspace_volumes_s3_external names must be unique."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external : can(regex("^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", lookup(v, "bucket_name", "")))
    ])
    error_message = "Each workspace_volumes_s3_external entry must set bucket_name, a valid S3 bucket name: 3 to 63 lowercase letters, digits, . and -."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external : !contains(keys(v), "aws_account_owner") || can(regex("^[0-9]{12}$", lookup(v, "aws_account_owner", "")))
    ])
    error_message = "Each workspace_volumes_s3_external aws_account_owner must be a 12-digit AWS account ID."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external : !contains(keys(v), "keys_prefix") || can(regex("^[a-zA-Z0-9!_.'()-][a-zA-Z0-9!_.'()/-]{0,254}/$", lookup(v, "keys_prefix", "")))
    ])
    error_message = "Each workspace_volumes_s3_external keys_prefix must be a key prefix ending with /, without a leading /, of letters, digits and !_.'()-/ (no * or ?, which IAM reads as wildcards), max 256 chars."
  }

  validation {
    condition = length(distinct([
      for v in var.workspace_volumes_s3_external : "${lookup(v, "bucket_name", "")}|${lookup(v, "keys_prefix", "")}"
    ])) == length(var.workspace_volumes_s3_external)
    error_message = "workspace_volumes_s3_external entries of one bucket must mount different keys_prefix."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external : !contains(keys(v), "kms_key_arn") || can(regex("^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/[a-zA-Z0-9-]+$", lookup(v, "kms_key_arn", "")))
    ])
    error_message = "Each workspace_volumes_s3_external kms_key_arn must be a KMS key ARN (arn:aws:kms:<region>:<account>:key/<id>), not an alias."
  }

  validation {
    condition = alltrue([
      for v in var.workspace_volumes_s3_external :
      can(regex("^\\.?[a-zA-Z0-9_-]+$", lookup(v, "default_mount_point", lookup(v, "name", ""))))
    ])
    error_message = "Each workspace_volumes_s3_external default_mount_point must be a directory name under the home directory: letters, digits, _ and -, optionally after a leading dot."
  }
}

variable "workspace_shared_storage_termination_protection" {
  description = <<-EOT
    Whether to refuse a plan that deletes a shared storage file system and its files.

    "enabled" refuses a change that deletes one: removing the last volume of
    workspace_volumes_efs, workspace_volumes_s3files or workspace_volumes_fsx, or
    any change that requires destroying the file system, or removing the last
    workspace_volumes_s3_owned entry of a bucket.
    "disabled" lets it through. `jd down` deletes them either way. AWS Backup
    keeps a deleted EFS file system's daily backups for 35 days, and FSx a final
    backup until you delete it; deleted buckets are gone.

    Recommended: enabled
  EOT
  type        = string

  validation {
    condition     = contains(["enabled", "disabled"], var.workspace_shared_storage_termination_protection)
    error_message = "workspace_shared_storage_termination_protection must be \"enabled\" or \"disabled\"."
  }
}

variable "workspace_volume_snapshots_enabled" {
  description = <<-EOT
    Whether to snapshot workspace volumes on a schedule.

    An Amazon Data Lifecycle Manager policy snapshots every EBS volume the ebs-sc
    StorageClass provisions (workspace home volumes) every
    workspace_volume_snapshot_interval_hours, keeping the latest
    workspace_volume_snapshot_retain_count per volume. Snapshots outlive their volume,
    so a deleted workspace or namespace can be restored from them.

    `jd down` deletes every snapshot of this deployment, whatever this value.

    Recommended: true
  EOT
  type        = bool
}

variable "workspace_volume_snapshot_interval_hours" {
  description = <<-EOT
    Hours between two snapshots of a workspace volume.

    Applies when workspace_volume_snapshots_enabled is true.

    One of 1, 2, 3, 4, 6, 8, 12 or 24.

    Recommended: 24
  EOT
  type        = number

  validation {
    condition     = contains([1, 2, 3, 4, 6, 8, 12, 24], var.workspace_volume_snapshot_interval_hours)
    error_message = "workspace_volume_snapshot_interval_hours must be one of 1, 2, 3, 4, 6, 8, 12 or 24."
  }
}

variable "workspace_volume_snapshot_retain_count" {
  description = <<-EOT
    Number of scheduled snapshots to keep per workspace volume.

    Applies when workspace_volume_snapshots_enabled is true; DLM deletes the oldest
    snapshot past this count.

    Recommended: 7
  EOT
  type        = number

  validation {
    condition     = var.workspace_volume_snapshot_retain_count >= 1 && var.workspace_volume_snapshot_retain_count <= 1000 && floor(var.workspace_volume_snapshot_retain_count) == var.workspace_volume_snapshot_retain_count
    error_message = "workspace_volume_snapshot_retain_count must be a whole number between 1 and 1000."
  }
}
