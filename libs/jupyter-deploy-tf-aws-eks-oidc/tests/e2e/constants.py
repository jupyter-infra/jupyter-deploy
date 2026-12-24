"""Shared constants for the EKS OIDC e2e suite."""

from pathlib import Path

WORKSPACE_NAMESPACE = "default"
WORKSPACES_DIR = Path(__file__).parent / "workspaces"

# Default WorkspaceTemplate this template ships (the fallback for workspaces that
# do not name a template). Its idle-timeout floor gates test_workspace_idleshutdown.
DEFAULT_WORKSPACE_TEMPLATE = "jupyterlab"
# The preset shared card, pinned Public: every other card pins OwnerOnly, so a Public
# workspace names it in templateRef and a namespace mapping keeps offering it.
SHARED_WORKSPACE_TEMPLATE = "jupyterlab-shared"
SHARED_WORKSPACE_TEMPLATE_DISPLAY_NAME = "JupyterLab (shared)"

# Synthetic user for impersonated workspaces (uses github: prefix to match Dex OIDC claims)
IMPERSONATED_USER = "github:e2e-other-user"

# Admin workspaces (created as the admin IAM identity)
ADMIN_WORKSPACES = ["e2e-jupyterlab-admin-public"]

# Workspaces created via impersonation during cluster seeding
SEEDED_WORKSPACES = ["e2e-jupyterlab-other-public", "e2e-jupyterlab-other-private"]

# Ordered mutating GPU cases (test_workspace_gpu) run as one
# enable_default_gpu_pool on->off window; the ordinal keeps them contiguous.
ORDER_GPU = 10
# Ordered mutating VS Code GPU cases (test_workspace_remote_gpu, gpu marker): both flags on->off,
# right after the GPU window (10 to 14); CI runs both in its GPU job.
ORDER_REMOTE_GPU = 15
# Ordered mutating workspace-namespace cases: the single -> multi migration module
# first, then test_workspace_namespaces, which applies one mapping for all its cases;
# together they take the ordinals 20 to 31.
ORDER_NAMESPACES = 20

GPU_POOL_FLAG = "enable_default_gpu_pool"
# The preset pool with alias gpu, deployed with the flag; it offers the cards the flag adds.
GPU_NODEPOOL = "workspace-gpu"
# The preset's pool with alias cpu, where the CPU cards run.
CPU_NODEPOOL = "workspace-cpu"
GPU_WORKSPACE = "e2e-gpu-workspace"
GPU_TEMPLATE_NAME = "jupyterlab-gpu"
GPU_SHARED_TEMPLATE_NAME = "jupyterlab-gpu-shared"
# Display name of the GPU card, rendered on the create page.
GPU_TEMPLATE_DISPLAY_NAME = "JupyterLab GPU"
# The GPU cards the module declares with the flag: a shape under the g4dn.xlarge
# allocatable, the smallest size of the pool.
GPU_TEMPLATE_CONFIG = {
    "name": GPU_TEMPLATE_NAME,
    "alias": "jupyterlab-gpu",
    "display_name": GPU_TEMPLATE_DISPLAY_NAME,
    "gpus": "1",
    "cpu": "3",
    "memory": "12Gi",
}
GPU_SHARED_TEMPLATE_CONFIG = {
    **GPU_TEMPLATE_CONFIG,
    "name": GPU_SHARED_TEMPLATE_NAME,
    "alias": "jupyterlab-gpu-shared",
    "access": "shared",
    "display_name": "JupyterLab GPU (shared)",
}
GPU_ROLE = "workspaces-gpu"
GPU_ROLE_SELECTOR = f"jupyter-deploy/role={GPU_ROLE}"
# The karpenter-nodepools chart names each pool's EC2NodeClass after the pool.
GPU_EC2NODECLASS = GPU_NODEPOOL

# Workspace-namespace cases (test_workspace_namespaces, test_workspace_single_to_multi_namespace).
NS_A = "e2e-ns-a"
NS_B = "e2e-ns-b"
NS_SMALL_TEMPLATE = "e2e-cpu-small"
NS_SMALL_TEMPLATE_CONFIG = {"name": NS_SMALL_TEMPLATE, "cpu": "1", "memory": "2Gi", "display_name": "E2E CPU Small"}
# Synthetic teams of JD_E2E_ORG, reached only through impersonation: they need not exist
# on GitHub, but the template refuses a mapped team absent from oauth_allowed_teams, so
# the modules allowlist them while they run.
NS_ONLY_A_TEAM = "e2e-ns-only-a"
NS_ONLY_B_TEAM = "e2e-ns-only-b"
NS_ONLY_DEFAULT_TEAM = "e2e-ns-only-default"
NS_REQUIRED_VARS = ["JD_E2E_USER", "JD_E2E_ORG", "JD_E2E_RBAC_TEAM"]
NS_RUNNING_TIMEOUT_S = 600
# Namespaces of the router chart and of the operator (the workspace_router_namespace and
# workspace_operator_namespace presets). The workspace-ingress NetworkPolicy admits the Traefik
# pods of the router namespace and every pod of the operator namespace.
ROUTER_NAMESPACE = "jupyter-k8s-router"
OPERATOR_NAMESPACE = "jupyter-k8s-system"
# Labels of the aws-oidc chart's Traefik pods, the only router-namespace pods the policy admits.
ROUTER_POD_LABELS = {"app": "traefik", "component": "router"}
WORKSPACE_STOP_PATCH = '{"spec":{"desiredStatus":"Stopped"}}'
WORKSPACE_START_PATCH = '{"spec":{"desiredStatus":"Running"}}'

# Ordered mutating remote-access cases (test_workspace_remote_access) run as one
# enable_default_vscode_app off->on->off window after the namespace modules. Remote access
# exists while a pool lists a card of an app reached over SSH, which the flag does for the vscode card.
ORDER_REMOTE_ACCESS = 40
VSCODE_FLAG = "enable_default_vscode_app"
# Lists the shared card on the cpu pool, and the shared GPU card on the gpu pool.
SHARED_WORKSPACES_FLAG = "enable_shared_workspaces"
VSCODE_TEMPLATE_NAME = "vscode"
VSCODE_TEMPLATE_CONFIG = {"name": VSCODE_TEMPLATE_NAME, "alias": "vscode", "app": "vscode", "display_name": "VS Code"}
# The manifest's entries for the images, the names `jd image` commands take.
JUPYTERLAB_IMAGE_NAME = "jupyterlab"
VSCODE_IMAGE_NAME = "vscode"
SIDECAR_IMAGE_NAME = "ws-proxy"
# The VS Code GPU card the GPU flag lists on the gpu pool while enable_default_vscode_app is on.
VSCODE_GPU_TEMPLATE_NAME = "vscode-gpu"
VSCODE_GPU_TEMPLATE_CONFIG = {
    "name": VSCODE_GPU_TEMPLATE_NAME,
    "alias": "vscode-gpu",
    "app": "vscode",
    "display_name": "VS Code GPU",
    "gpus": "1",
    "cpu": "3",
    "memory": "12Gi",
}
VSCODE_WORKSPACE = "e2e-vscode-workspace"
VSCODE_GPU_WORKSPACE = "e2e-vscode-gpu-workspace"
# A pool-bound VS Code config the first CPU pool offers during the window, pinned to a small shape.
VSCODE_SMALL_TEMPLATE = "e2e-vscode-small"
VSCODE_SMALL_TEMPLATE_CONFIG = {
    "name": VSCODE_SMALL_TEMPLATE,
    "app": "vscode",
    "cpu": "1",
    "memory": "2Gi",
    "display_name": "E2E VS Code Small",
}
# The aws-oidc chart's WebSocket strategy (engine/workspace_remote_access.tf) and the
# sidecar it adds to each VS Code workspace pod, listening on SIDECAR_PORT.
WEBSOCKET_STRATEGY = "websocket-access-strategy"
SIDECAR_CONTAINER = "ws-proxy"
SIDECAR_PORT = 8080
WORKSPACE_APP_PORT = 8888

# Ordered mutating Kiro Crew cases (test_workspace_kirocrew) run as one enable_default_kirocrew_app
# off->on->off window right after the remote-access one (40 to 45), with enable_default_vscode_app
# off: a Kiro Crew card alone turns remote access on.
ORDER_KIROCREW = 46
KIROCREW_FLAG = "enable_default_kirocrew_app"
KIROCREW_TEMPLATE_NAME = "kirocrew"
KIROCREW_TEMPLATE_CONFIG = {
    "name": KIROCREW_TEMPLATE_NAME,
    "alias": "kirocrew",
    "app": "kirocrew",
    "display_name": "Kiro Crew",
}
KIROCREW_WORKSPACE = "e2e-kirocrew-workspace"
# Where the Kiro Crew gateway listens, on the pod's loopback interface only.
KIROCREW_GATEWAY_PORT = 5476
# The apps reached over SSH: a card of one of them that a pool lists turns remote access on.
REMOTE_ACCESS_APPS = ("vscode", "kirocrew")

# Ordered mutating cases of the POSIX shared storage (test_workspace_shared_storage.py): one
# window, after the remote-access modules, declaring volumes of every file system type at once.
ORDER_SHARED_STORAGE = 50
# The two volumes of each type: the user's own (sharing = "user", mounted at ~/private) and
# the namespace's (~/shared). The private cards mount both, the shared cards the namespace's.
STORAGE_VOLUMES = [
    {"name": "home", "sharing": "user", "default_mount_point": "private"},
    {"name": "team", "default_mount_point": "shared"},
]
STORAGE_USERS_VOLUME = "home"
STORAGE_NAMESPACE_VOLUME = "team"
# Refuses the plan that removes the last volume, so the window lifts it for its last apply.
STORAGE_TERMINATION_PROTECTION = "workspace_shared_storage_termination_protection"
# Where the cards mount the volumes.
SHARED_STORAGE_PRIVATE_MOUNT = "/home/jovyan/private"
# Where the cards' init container alone mounts the users directories (the chart's userVolumesRoot).
SHARED_STORAGE_USERS_INIT_ROOT = "/mnt/user-volumes"
SHARED_STORAGE_NAMESPACE_MOUNT = "/home/jovyan/shared"
# Two users, each with a private workspace and a shared one, in each type's namespace a.
STORAGE_USER_A = IMPERSONATED_USER
STORAGE_USER_B = "github:e2e-storage-user-b"
STORAGE_WORKSPACE_A = "e2e-storage-alice"
STORAGE_WORKSPACE_B = "e2e-storage-bob"
STORAGE_WORKSPACE_SHARED_A = "e2e-storage-team-alice"
STORAGE_WORKSPACE_SHARED_B = "e2e-storage-team-bob"
# Alice's other workspaces: a second shared one in namespace a, a private and a shared one in namespace b.
STORAGE_WORKSPACE_SHARED_A_2 = "e2e-storage-team-alice-2"
STORAGE_WORKSPACE_A_NS_B = "e2e-storage-alice-ns-b"
STORAGE_WORKSPACE_SHARED_A_NS_B = "e2e-storage-team-alice-ns-b"
# The namespace b every series shares, where their workspaces carry the type as a suffix: the
# template drops at most 5 namespaces per change, which is how the window closes.
STORAGE_NAMESPACE_B = "e2e-storage-b"
# The browser user's private workspace, for the cases that write through JupyterLab.
STORAGE_WORKSPACE_UI_PRIVATE = "e2e-storage-ui-private"
# The card mounting the volumes of every type, and Alice's and Bob's workspaces on it.
ALL_STORAGE_CARD = "e2e-all-storage"
STORAGE_WORKSPACE_ALL_A = "e2e-storage-all-alice"
STORAGE_WORKSPACE_ALL_B = "e2e-storage-all-bob"
# Ordered mutating cases of the S3 mounts (test_workspace_s3_mounts.py): one window, after
# the POSIX shared storage's, declaring two owned volumes on the default bucket, each under
# its own key prefix. The private cards mount both, the shared card the first.
ORDER_S3_MOUNTS = 70
S3_OWNED_VOLUMES = [
    {"name": "models", "keys_prefix": "models/"},
    {"name": "features", "keys_prefix": "features/", "default_mount_point": "feats"},
]
S3_MOUNT = "/home/jovyan/models"
S3_MOUNT_FEATURES = "/home/jovyan/feats"
# The uid the deployment reserves for itself (engine/workspace_storage.tf).
JD_UID = "1343225856"
# The label the operator reads a namespace's gid from, and the one it stamps a workspace's uid in.
POSIX_GID_LABEL = "workspace.jupyter.org/posix-gid"
POSIX_UID_LABEL = "workspace.jupyter.org/posix-uid"
# The env entry each JupyterLab card pins (engine/workspaces.tf), and the package it gates.
RTC_ENV_NAME = "JUPYTER_RTC_ENABLED"
RTC_PACKAGE = "jupyter-server-documents"
