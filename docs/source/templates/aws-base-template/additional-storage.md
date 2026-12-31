# Additional Storage

The template keeps the **JupyterLab** home directory on an EBS volume attached to the instance.
You can mount more EBS volumes and EFS file systems as directories under that home directory.

![Additional storage](diagrams/additional-storage.svg)

## Choose a storage type

| | EBS | EFS |
|---|---|---|
| Variable | `additional_ebs_mounts` | `additional_efs_mounts` |
| Capacity | fixed, `size_gb`; grows but never shrinks | elastic |
| Availability | the instance's availability zone | regional |
| Backups | `jd volume backup`, for volumes the template creates | none from `jd` |
| Best for | fast storage for this instance | data you share with other instances or deployments |

Each list takes at most 5 entries.

```{warning}
AWS can grow an EBS volume but never shrink it: lowering `size_gb` fails at `jd up`. After a
resize, AWS refuses another one on the same volume for at least 6 hours. The template does not
grow the file system on the volume either, so the extra space stays unused until you extend it
on the instance. Pick a size with room to spare.
```

## Add volumes

Declare the volumes in the `overrides:` block of `variables.yaml`, then run `jd config` and `jd up`:

```yaml
overrides:
  additional_ebs_mounts:
    - name: data
      mount_point: data              # ~/data
      size_gb: "100"
  additional_efs_mounts:
    - name: shared
      mount_point: shared            # ~/shared
```

An entry with `name` creates the volume or file system. To mount an existing one instead,
pass its `id`:

```yaml
overrides:
  additional_ebs_mounts:
    - id: vol-0123456789abcdef0
      mount_point: datasets          # ~/datasets
  additional_efs_mounts:
    - id: fs-0123456789abcdef0
      mount_point: team              # ~/team
```

An existing EBS volume must be in the instance's availability zone.

## Switch availability zone

An EBS volume lives in one availability zone and cannot move to another. When you change
`availability_zone`, for example because your instance type has no capacity left in the current
zone, the template replaces every EBS volume it created, and the new volumes start empty.

Back up the volumes first, then let `jd` recreate them from their latest backups in the new zone:

```bash
jd volume backup --all
jd config --restore-volumes --availability-zone us-west-2b
jd up
```

`jd config --restore-volumes` refuses when the backups are older than the last time the app ran.
Volumes you mount by `id` and EFS file systems are not affected: move an existing EBS volume
yourself, and EFS is reachable from every zone.

## Keep volumes after jd down

Set `persist` to `"true"` on an entry with `name` to keep the volume or file system when you take
down the deployment, along with its backups. Mount it again later by its `id`.

```yaml
overrides:
  additional_ebs_mounts:
    - name: data
      mount_point: data
      persist: "true"
```

`jd down` deletes every other volume and file system the template created, with their data and backups.

## Manage volumes

```bash
# list the volumes: home, home/data, home/shared
jd volume list

# volume or file system details, and latest backup
jd volume show --name home/data
jd volume status --name home/shared

# back up the home volume and every EBS volume the template created
jd volume backup --all
```
