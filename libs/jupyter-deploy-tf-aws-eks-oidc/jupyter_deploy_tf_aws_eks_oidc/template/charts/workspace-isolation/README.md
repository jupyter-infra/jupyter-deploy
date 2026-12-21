# workspace-isolation

Keeps workspace pods off the shared file servers (FSx for Lustre, EFS, S3 Files). The nodes mount
these file systems and hand each workspace only its own directories; this chart stops a workspace
from bypassing the node and speaking the file protocol itself.

## Threat scenario

- **Who:** any workspace user, or any code running in a workspace (a notebook, a package, an agent).
  No cluster permission is needed beyond creating a workspace.
- **What:** the shared file servers. They sit in the cluster's VPC and accept connections from the
  nodes' security group, which workspace pods share (the VPC CNI gives pods the node's security
  groups).
- **How:** the process opens its own Lustre (TCP 988) or NFS (TCP 2049) connection to the file
  server and claims another user's uid.
  - Lustre has no per-client authentication: the server trusts the uid a client asserts once the
    connection comes from a source port below 1024, a port only root could traditionally bind.
    containerd 2 sets `net.ipv4.ip_unprivileged_port_start=0` in every pod, so any unprivileged
    process can bind one.
  - EFS and S3 Files speak NFS. Their file-system policy already grants mounts to the EFS CSI node
    role only and requires TLS, so an unauthenticated client is refused there.

## Impact on exploit

Claiming a uid on FSx gives that uid's access to the whole file system, past the directory the
workspace was given. It leads to:

- reading and modifying every other user's private user-volume directory;
- reading and modifying every namespace's shared directories, regardless of team membership;
- code execution as another user, by planting files their workspace later runs (shell startup
  files, notebooks, packages).

Root squash maps uid `0` to `65534`, so only root-owned paths stay out of reach.

## Mitigation

The three layers are independent: each alone stops the Lustre attack, and the last also covers
NFS.

### Layer 1: the pod sysctl

Every card in `workspace-defaults` sets `net.ipv4.ip_unprivileged_port_start=1024` on the pod.
It's a namespaced, "safe" sysctl: it applies only to the pod's network namespace and needs no
kubelet allowlist. With every capability dropped, workspace processes can no longer bind a port
below `1024`, so Lustre treats them as untrusted. The node's own Lustre client runs on the host
network and is unaffected.

### Layer 2: the admission policy

`jupyter-deploy-workspace-pod-ports` (a ValidatingAdmissionPolicy) refuses to create any pod
labelled `workspace.jupyter.org/component=workspace` that lacks that sysctl with value `1024`.
It catches workspace pods the cards don't shape: a workspace created before the cards pinned its
security contexts, or an old ReplicaSet recreating a pod from its former template.

- It fails closed: `failurePolicy: Fail`, and a CEL error also denies.
- It matches CREATE only: Kubernetes refuses any change to a pod's sysctls afterwards.
- It keys on the operator's label, which every workspace pod carries; team members can create
  workspaces but not pods.
- It denies only on a deployment with an FSx file system: only Lustre trusts a client's source
  port, so without FSx the sysctl protects nothing. Elsewhere it lets the pod in with a warning and an audit annotation
  (`podPortsValidationActions`).

### Layer 3: the egress NetworkPolicy

`workspace-egress` lets workspace pods open TCP connections to any destination on every port but
the file servers': Lustre `988` and `1018`-`1023`, NFS 2049 (`egressTcpPorts`). UDP stays fully
open (DNS); neither file server serves UDP. The node mounts run on the host network, which no
NetworkPolicy selects. With an Egress policy, anything not listed is denied, so the chart refuses
an empty `egressTcpPorts`.

The VPC CNI enforces it in standard mode, which leaves a short window at pod start where traffic
is allowed: this layer backs up the first two rather than replacing them.

## Scope

- **Admission policy:** cluster-wide. Its binding has no namespace selector, so it covers workspace
  pods in every namespace, the shared namespace included.
- **NetworkPolicy:** one per namespace in `workspaceNamespaces`. The template sets it to every
  workspace namespace, `default` and the shared namespace; a namespace added later gets its policy on the
  next `jd up`.
- **Release:** installed once, in the shared namespace.
- **Ordering:** the FSx file system waits for this release, then for a check that no running
  workspace pod lacks the sysctl, so FSx never comes up beside an unfenced workspace.
- **Out of scope:** pods without the workspace label (system components, the FSx scaffold Jobs)
  and the nodes, which reach the file servers legitimately.
