# Run by the user-directories init container (templates/workspace-template.yaml), as the
# workspace owner, with the root of each user volume the card mounts at <root>/<claim>
# ($1 is <root>). A root is mode 1777: everyone may create and list entries, and the
# sticky bit (leading 1) lets only an entry's owner remove or rename it, as in /tmp. To
# mount one entry into the workspace (subPath), the kubelet first opens the root for
# reading, and the file system treats it, root on the node, as nobody (65534), hence
# readable by others. Only this container mounts a root.
#
# Creates <root>/<claim>/<uid> mode 0700 and checks that the entry is the owner's own
# directory: another uid could have created it (a symlink or a directory of its own) to
# read what the owner saves. The workspace container then mounts that entry alone
# (subPath <uid>), so it never depends on a path its owner can change. Fails the pod
# otherwise, naming the entry, until an administrator removes it.
set -u

root=$1
uid=$(id -u)
status=0

for volume in "$root"/*; do
    [ -d "$volume" ] || continue
    dir="$volume/$uid"
    # mkdir neither follows a symlink nor changes an existing entry; -m sets the mode exactly.
    mkdir -m 0700 "$dir" 2>/dev/null
    if [ -L "$dir" ] || [ ! -d "$dir" ]; then
        echo "${dir#"$root"/}: not a directory; ask an administrator to remove it." >&2
        status=1
        continue
    fi
    owner=$(stat -c %u "$dir")
    if [ "$owner" != "$uid" ]; then
        echo "${dir#"$root"/}: belongs to uid $owner, not $uid; ask an administrator to remove it." >&2
        status=1
        continue
    fi
    # Re-tightens a directory its owner opened up.
    chmod 0700 "$dir" || status=1
done

exit "$status"
