#!/bin/bash
# Starts the workspace application under the uid the template assigns: the owner's on
# private cards, the namespace's on shared ones. Neither is in the image's /etc/passwd,
# so the first start appends an entry naming the uid "jovyan", and the namespace group
# after the namespace, for every process of the container, `jd server exec` included.
# The image leaves both files writable: the container runs a single uid that can never
# become root (runAsNonRoot, no privilege escalation, no capabilities), so the entries
# grant nothing. Then links each user volume the card mounts to the user's own
# directory in it.
# Keep in sync with the copy in the other applications/ image.
set -euo pipefail

umask 0002

uid=$(id -u)
gid=$(id -g)
export HOME=/home/jovyan USER=jovyan

if ! getent passwd "$uid" >/dev/null; then
    echo "jovyan:x:${uid}:${gid}:jovyan:${HOME}:/bin/bash" >>/etc/passwd
fi
# The namespace group (the primary group on shared cards, a supplemental one on
# private cards) gets the namespace's name, every other group "jovyan".
for g in $(id -G); do
    if ! getent group "$g" >/dev/null; then
        if [ "$g" = "${WORKSPACE_NAMESPACE_GID:-}" ]; then
            echo "${WORKSPACE_NAMESPACE}:x:${g}:" >>/etc/group
        else
            echo "jovyan:x:${g}:" >>/etc/group
        fi
    fi
done

# The card mounts each user volume at /mnt/shared-storage/<mount point>: a directory each
# user may create an entry in, but neither list nor remove another's (mode 1733). The
# entrypoint creates the user's own entry, named after the uid, and links ~/<mount point>
# to it, where the file browser shows it. A uid is the same in every workspace of its
# user: a second private workspace, or one recreated after a delete, finds the entry
# already there and links the same directory, so all of a user's private workspaces
# share it, live (EFS mounts in many pods at once). A failure only warns: the
# application starts either way.
# TODO: drop once the operator mounts each user's own directory (jupyter-infra/jupyter-k8s#525).
link_user_volume() {
    local root=$1 link=$2 own="$1/$uid"
    # Already there on a later start or in another of the user's workspaces: keep it.
    mkdir -m 0700 "$own" 2>/dev/null || true
    if [ "$(stat -c %u "$own" 2>/dev/null)" != "$uid" ]; then
        # A link a previous start left would lead into the other user's directory: drop it.
        if [ -L "$link" ]; then rm -f "$link"; fi
        echo "WARNING: $own is missing or belongs to another user; $link is not linked. Ask an administrator to remove it." >&2
    elif [ -e "$link" ] && [ ! -L "$link" ]; then
        echo "WARNING: $link exists and is not a link; rename it to link your volume there." >&2
    else
        # Re-tighten the entry, then point ~/<mount point> at it: -f replaces the link a
        # previous start left, -n replaces the link itself rather than creating one inside
        # the directory it points to. The link lives on the home volume, so it survives
        # restarts; this refreshes it on every start.
        chmod 0700 "$own" && ln -sfn "$own" "$link"
    fi
}
# Links left by a volume the card no longer mounts point nowhere: drop them.
for l in "$HOME"/* "$HOME"/.[!.]*; do
    if [ -L "$l" ] && [ ! -e "$l" ] && [[ "$(readlink "$l")" == /mnt/shared-storage/* ]]; then
        rm -f "$l"
    fi
done
for root in /mnt/shared-storage/* /mnt/shared-storage/.[!.]*; do
    if [ -d "$root" ]; then
        link_user_volume "$root" "$HOME/${root##*/}" || echo "WARNING: could not link $HOME/${root##*/} to its volume." >&2
    fi
done

exec "$@"
