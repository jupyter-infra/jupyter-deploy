"""E2E tests for the POSIX identity of workspaces on the EKS OIDC template.

Private cards run a workspace as its owner's uid, which the operator allocates once per user
and records in a PosixIdentity; shared cards run it as the namespace's gid, the
workspace.jupyter.org/posix-gid label Terraform puts on the namespace. Read-only: the seeded
workspaces cover one of each.
"""

import json

import pytest
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.kubernetes.kubectl import run_kubectl
from pytest_jupyter_deploy.kubernetes.namespace import get_namespace_labels
from pytest_jupyter_deploy.workspaces.kubectl import kubectl_get_workspace_pod

from .constants import (
    IMPERSONATED_USER,
    POSIX_GID_LABEL,
    POSIX_UID_LABEL,
    WORKSPACE_NAMESPACE,
)

PRIVATE_WORKSPACE = "e2e-jupyterlab-other-private"
SHARED_WORKSPACE = "e2e-jupyterlab-admin-public"

pytestmark = pytest.mark.usefixtures("kubernetes_cluster_login", "seeded_cluster")


def _exec(e2e_deployment: EndToEndDeployment, name: str, script: str) -> str:
    result = e2e_deployment.cli.run_exec_with_retry(
        ["jupyter-deploy", "server", "exec", "--name", name, "--", f"bash -c '{script}'"]
    )
    # Skip the rules `jd server exec` draws around the command's output.
    return "\n".join(line for line in result.stdout.splitlines() if not line.startswith("─")).strip()


def _namespace_gid() -> int:
    return int(get_namespace_labels(WORKSPACE_NAMESPACE)[POSIX_GID_LABEL])


def _posix_identity_uid(username: str) -> int:
    identities = json.loads(run_kubectl("get", "posixidentities", "-o", "json", check=True).stdout)["items"]
    uids = [int(i["metadata"]["name"].removeprefix("uid-")) for i in identities if i["spec"]["username"] == username]
    assert len(uids) == 1, f"expected one PosixIdentity for {username}, found {uids}"
    return uids[0]


def test_namespace_gid_matches_the_output(e2e_deployment: EndToEndDeployment) -> None:
    """The namespace carries the gid the deployment reports, in the deployer's upper range."""
    gids = json.loads(e2e_deployment.cli.get_str_output("workspace_namespace_gids"))
    assert int(gids[WORKSPACE_NAMESPACE]) == _namespace_gid()
    assert 1343225856 <= _namespace_gid() <= 2147483647


def test_private_workspace_runs_as_its_owner(e2e_deployment: EndToEndDeployment) -> None:
    """A private card's workspace runs as its owner's allocated uid, with the namespace group."""
    uid = _posix_identity_uid(IMPERSONATED_USER)
    assert uid != 1000, "the owner's uid must not be the image's jovyan uid"

    workspace = json.loads(
        run_kubectl("get", "workspace", PRIVATE_WORKSPACE, "-n", WORKSPACE_NAMESPACE, "-o", "json", check=True).stdout
    )
    assert workspace["metadata"]["labels"][POSIX_UID_LABEL] == str(uid)

    ids = _exec(e2e_deployment, PRIVATE_WORKSPACE, "id -u; id -g; id -G")
    lines = ids.splitlines()
    assert int(lines[0]) == uid and int(lines[1]) == uid, ids
    assert str(_namespace_gid()) in lines[2].split(), f"namespace gid missing from the groups: {ids}"


def test_shared_workspace_runs_as_the_namespace(e2e_deployment: EndToEndDeployment) -> None:
    """A shared card's workspace runs as the namespace's gid, as uid and group alike."""
    gid = _namespace_gid()
    ids = _exec(e2e_deployment, SHARED_WORKSPACE, "id -u; id -g").splitlines()
    assert [int(i) for i in ids] == [gid, gid]


def test_workspace_user_has_a_name(e2e_deployment: EndToEndDeployment) -> None:
    """The entrypoint names the assigned uid and the namespace group, for exec sessions too."""
    assert _exec(e2e_deployment, PRIVATE_WORKSPACE, "whoami") == "jovyan"
    assert _exec(e2e_deployment, SHARED_WORKSPACE, "id -gn") == WORKSPACE_NAMESPACE


def test_workspace_pod_is_hardened() -> None:
    """The pod refuses root and image-declared groups, and the container drops every privilege."""
    pod = kubectl_get_workspace_pod(PRIVATE_WORKSPACE, WORKSPACE_NAMESPACE)
    pod_context = pod["spec"]["securityContext"]
    assert pod_context["runAsNonRoot"] is True
    assert pod_context["supplementalGroupsPolicy"] == "Strict"
    # The operator puts the workspace container first.
    context = pod["spec"]["containers"][0]["securityContext"]
    assert context["allowPrivilegeEscalation"] is False
    assert context["capabilities"]["drop"] == ["ALL"]
