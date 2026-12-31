# Shared Storage

Each workspace keeps its home directory on its own EBS volume. Shared storage adds directories
under that home directory whose files outlive the workspace: a private directory that follows
a user across workspaces, a team directory every member of a namespace reads and writes, or
read-only datasets and models from S3.

You declare the volumes in template variables, then attach them to workspace cards: every
workspace created from a card mounts that card's volumes. Users never pick volumes themselves.

![Shared storage](diagrams/shared-storage.svg)

## Declare volumes

Declare the volumes in the `overrides:` block of `variables.yaml`, one list per storage type:

```yaml
overrides:
  workspace_volumes_efs:
    - name: home
      sharing: user
      default_mount_point: private   # ~/private
    - name: team                     # ~/team
```

The template creates one file system per storage type the first time you declare a volume of
that type.

## Choose how volumes are shared

| Sharing | Set with | Use it for |
|---|---|---|
| **user** | `sharing: user` | a private directory that follows its user into every workspace and namespace |
| **namespace** | `sharing: namespace` (default) | a team directory that every member of a namespace reads and writes |

Each storage type holds at most one volume per sharing mode.

Each file has a POSIX owner and group, and what a workspace opens depends on the identity it runs as:

- **Private workspaces**: run as the user's uid, with the namespace's gid as a supplemental group.
  A user directory is `0700` and belongs to its user, so nobody else opens it. A namespace
  directory belongs to the namespace's gid: files a user creates there belong to that user and
  stay writable by the rest of the namespace.
- **Shared workspaces**: run as the namespace's uid and gid, so the files they create belong to
  the namespace. They mount namespace volumes only, never user volumes.

## Attach volumes to cards

A card lists its volumes in `volumes`, as `<type>-<name>`, or `<type>-<name>:<mount-point>` to
mount the volume somewhere else than its `default_mount_point`:

```yaml
overrides:
  workspace_templates:
    - name: jupyterlab
      alias: jupyterlab
      display_name: JupyterLab
      volumes: efs-home,efs-team  # ~/private and ~/team
    - name: jupyterlab-shared
      alias: jupyterlab-shared
      access: shared
      display_name: JupyterLab (shared)
      volumes: efs-team  # ~/team; shared cards cannot mount user volumes
```

Overriding `workspace_templates` replaces the preset list: keep every card you offer.

A namespace gets a volume only through the cards it offers. With several namespaces:

- **Namespace volumes**: each namespace gets its own directory, so one team never sees another
  team's files.
- **User volumes**: the same directory follows a user into every namespace they belong to.

To give a volume to some namespaces only, attach it to a card that only those namespaces list in
their `templates` key; see [Team Isolation](team-isolation.md).

Then run `jd config` and `jd up`. New workspaces mount the card's volumes. When you change the
volumes of a card that existing workspaces use, `jd config` lists those workspaces with the
command that updates them.

## Use different storage types

The template supports several types of storage infrastructure. Most deployments should use EFS
for personal and team files, plus read-only S3 mounts for datasets and models.

```{tip}
Keep dynamic, workload-bound build environments on the workspace EBS volume: EFS and S3 Files
slow down when handling many small files.
```

Add FSx for Lustre for AI workloads where performance is critical. For example:

- reading and writing large datasets for data preparation
- reading and writing checkpoints at high throughput, such as in AI training
- reading model weights for serving

| | EFS | FSx for Lustre | S3 Files | S3 (read-only) |
|---|---|---|---|---|
| Variable | `workspace_volumes_efs` | `workspace_volumes_fsx` | `workspace_volumes_s3files` | `workspace_volumes_s3_owned`, `workspace_volumes_s3_external` |
| Card reference | `efs-<name>` | `fsx-<name>` | `s3files-<name>` | `s3own-<name>`, `s3ext-<name>` |
| Use cases | personal and team files | performance-sensitive data or AI workloads (weights, checkpoints, etc.) | files that external workloads seed or update through S3 | S3-based data stores |
| File operations | full POSIX | full POSIX | POSIX except hard links | read and list only |
| Capacity | elastic | provisioned, 1.2 TiB minimum | elastic | elastic |
| Lifecycle | created by the template | created by the template | created by the template | created by the template, or an existing bucket |
| Backups | daily AWS Backup, kept 35 days | daily, kept 7 days; on demand with `jd volume backup`; a final backup on deletion | bucket versioning, previous versions kept 30 days | created buckets: versioning, previous versions kept 30 days; existing buckets: the owner's policy |
| Performance | throughput scales with use, slow on many small files | lowest latency, throughput set per TiB | throughput scales with use, slow on many small files | fast on large files, slow on many small ones |
| Synchronization | immediate across workspaces | immediate across workspaces | immediate across workspaces, about a minute to S3 | new objects appear in running workspaces |
| Scope | regional, mountable from every availability zone | bound to one availability zone | regional, mountable from every availability zone: S3 Files serves NFS, the same protocol as EFS | regional: the mount reads the bucket from the cluster's region only |

## Mount S3 prefixes as read-only

S3 volumes are read-only in workspaces: write data to the bucket from outside, for example with
a pipeline or `aws s3 sync`, and the files appear in running workspaces.

```yaml
overrides:
  workspace_volumes_s3_owned:          # buckets the deployment creates
    - name: models
      keys_prefix: models/             # ~/models
  workspace_volumes_s3_external:       # existing buckets, never modified
    - name: datasets
      bucket_name: acme-datasets
      keys_prefix: curated/            # ~/datasets
  workspace_templates:
    - name: jupyterlab
      alias: jupyterlab
      display_name: JupyterLab
      volumes: efs-home,efs-team,s3own-models,s3ext-datasets
```

An external bucket must be in the cluster's region. For a bucket in another account, set
`aws_account_owner`, and `kms_key_arn` when its objects use a customer managed KMS key.

S3 objects have no POSIX owner, so every file in an S3 mount belongs to the deployment and to
the namespace's group: files are `0440` and directories `0550`. Private workspaces read them
through their supplemental namespace group, shared workspaces through their own group, and
nobody writes. Every namespace that mounts the same volume sees the same objects.

## Size FSx for Lustre

FSx volumes take the same keys as EFS ones. Size the file system with
`workspace_storage_fsx_size_gib` (`1200`, or a multiple of `2400`) and
`workspace_storage_fsx_throughput_mibps_per_tib` (`125`, `250`, `500` or `1000`):

```yaml
overrides:
  workspace_volumes_fsx:
    - name: scratch                    # ~/scratch, per namespace
  workspace_storage_fsx_size_gib: 2400
  workspace_storage_fsx_throughput_mibps_per_tib: 250
```

The file system lives in one availability zone. Workspaces in other zones still mount it, with
added latency and cross-zone transfer costs. Capacity grows in place but never shrinks.

## Backup volumes

Most volumes are backed up automatically:

- **EFS**: AWS Backup takes a daily backup, kept 35 days.
- **S3 Files**: the bucket keeps previous versions of modified or deleted files for 30 days.
- **S3 (read-only)**: buckets the template creates keep previous versions for 30 days. Existing
  buckets follow their owner's policy.
- **FSx for Lustre**: FSx takes a daily backup, kept 7 days, and a final backup when the file
  system is deleted.

You can also back up FSx on demand, for example before a large training run. A backup covers the
whole file system, and workspaces keep using it meanwhile:

```bash
# find the FSx volume, e.g. fsx-scratch
jd volume list

# back up the FSx file system
jd volume backup --name fsx-scratch
```

## Remove a volume

`jd config` refuses to remove a volume that a live workspace still mounts. A removed volume's
files stay on the file system until an admin deletes them; the project's `TROUBLESHOOT.md`
explains how.

Removing the last volume of a file system or bucket deletes it with all its files.
`workspace_shared_storage_termination_protection` (`enabled` by default) refuses such a change.

```{warning}
`jd down` deletes every file system and bucket the deployment created, with their files.
External buckets stay untouched.
```
