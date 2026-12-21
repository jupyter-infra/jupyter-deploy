#!/bin/bash
# Starts the workspace application under the uid the template assigns: the owner's on
# private cards, the namespace's on shared ones.
#
# Neither uid is in the image's /etc/passwd, and a process whose uid has no entry has no
# user name: the shell prompt shows "I have no name!", `whoami` and `id -un` fail, and
# tools that look the user up (git, ssh, some pip and conda paths) break. So the first
# start appends an entry naming the uid "jovyan". It also names each group of the
# process, so that `ls -l` on a namespace's shared directory shows the namespace's name
# rather than a bare number. The entries hold for every process of the container,
# `jd server exec` included.
#
# The image leaves both files writable, which is safe: the container runs a single uid
# that can never become root (runAsNonRoot, no privilege escalation, no capabilities),
# so an entry only names the uid the process already runs as and grants nothing.
#
# Per-user volumes need nothing here: the card mounts the owner's own directory of each
# at ~/<mount point>, and its init container creates that directory before this starts.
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

exec "$@"
