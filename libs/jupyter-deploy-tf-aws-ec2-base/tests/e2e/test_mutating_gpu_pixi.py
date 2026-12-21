"""Apply #1 of the mutating pass: CPU + uv -> GPU + pixi + external volumes + log retention.

**This file and ``test_mutating_cpu_uv.py`` mutate ONE deployment in place, in order.** That is
the design, not an accident of history. The alternative — one deployment per configuration, an
apply each — costs far more wall-clock and covers *less*, because the thing under test is the
transition, not the end state:

  - terraform replacing the instance under a persisted data volume,
  - the volume reattaching and remounting at boot,
  - the package-manager environment rebuilding from scratch,
  - the app returning on the same domain, with its ACME cert intact.

A separate deployment per configuration exercises none of that: one deployed straight onto a GPU
with pixi never performs the swap. It is also not what a user does — a user changes their mind
about their instance and runs `jd config && jd up`.

This apply also provisions the external mounts and seeds the flag files that
``test_mutating_cpu_uv.py`` asserts survived its own replacement, so run the pass in order — the
``ORDER_*`` constants in ``constants.py`` encode it.

Not covered here: per-volume file/directory operation matrices. ``test_home_volume.py`` exercises
the same mount machinery against the home volume, and ``test_mutating_cpu_uv.py`` adds a write probe
and a `df` check per external volume — which is what distinguishes a real mount from a directory
that fell back to the root volume.
"""

from pathlib import Path

import pytest
from pytest_jupyter_deploy.deployment import EndToEndDeployment
from pytest_jupyter_deploy.files import verify_dir_exists_on_server, verify_file_exists_on_server
from pytest_jupyter_deploy.notebook import delete_notebook, run_notebook_in_jupyterlab, upload_notebook
from pytest_jupyter_deploy.oauth2_proxy.github import GitHubOAuth2ProxyApplication
from pytest_jupyter_deploy.plugin import skip_if_testvars_not_set

from .constants import EBS_FLAG, EBS_MOUNT, EFS_FLAG, EFS_MOUNT, HOME_FLAG, ORDER_MUTATING_GPU_PIXI
from .tls import served_certificate, verify_same_certificate_served

# A GPU instance swap provisions a DLAMI and can exceed the default deploy timeout.
_GPU_APPLY_TIMEOUT_SECONDS = 3600


@pytest.mark.order(ORDER_MUTATING_GPU_PIXI)
@pytest.mark.mutating
@pytest.mark.gpu
@skip_if_testvars_not_set(["JD_E2E_GPU_INSTANCE", "JD_E2E_LARGER_LOG_RETENTION_DAYS"])
def test_switch_to_gpu_pixi_with_external_volumes(
    e2e_deployment: EndToEndDeployment,
    github_oauth_app: GitHubOAuth2ProxyApplication,
    gpu_instance_type: str,
    larger_log_retention_days: int,
    logged_user: str,
) -> None:
    """One apply changes instance type, package manager, volumes and log retention together.

    Four changes in one `jd up` because that is the realistic shape of a user's second thought,
    and because bundling them costs one instance replacement instead of four. What the assertions
    pin is everything that must be TRUE ACROSS that replacement:

    - the instance id changes (the GPU DLAMI forces a replacement — this is the swap happening),
    - the deployment id does NOT (it suffixes every SSM document name, so a swap that regenerated
      it would break every `jd host`/`jd server` command at once),
    - the home-volume flag file is still there (the data volume reattached and remounted),
    - the same TLS certificate is served (restored from the certs secret, not re-requested from
      Let's Encrypt; this is the first swap after the fresh deploy, so it is where a deploy that
      never saved its certificate shows up),
    - the app answers over HTTPS again,
    - the external volumes are mounted.

    Note on the log-retention choice: raising the *volume size* would be the more obvious config
    change, but AWS EBS enforces a 6-hour cooldown between volume modifications, which would make
    this test unrunnable twice in a day. ``log_files_retention_days`` is the innocuous stand-in.
    """
    e2e_deployment.ensure_server_running()
    e2e_deployment.ensure_authorized([logged_user], "", [])

    instance_id_before = e2e_deployment.cli.get_str_output("instance_id")
    deployment_id_before = e2e_deployment.cli.get_str_output("deployment_id")
    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "touch", HOME_FLAG])
    certificate_before = served_certificate(e2e_deployment)

    # Set one variable through variables.yaml and the rest through injected CLI flags, so both
    # configuration surfaces are exercised by the same apply.
    e2e_deployment.update_override_value("log_files_retention_days", larger_log_retention_days)
    e2e_deployment.ensure_deployed_with(
        [
            "--instance-type",
            gpu_instance_type,
            "--jupyter-package-manager",
            "pixi",
            "--additional-ebs-mounts",
            EBS_MOUNT,
            "--additional-efs-mounts",
            EFS_MOUNT,
        ],
        timeout_seconds=_GPU_APPLY_TIMEOUT_SECONDS,
    )

    # After an instance replacement the SSM agent needs to re-register before any `server exec`
    # works; ensure_server_running waits for that rather than failing on a transient.
    e2e_deployment.ensure_server_running()
    e2e_deployment.ensure_authorized([logged_user], "", [])

    instance_id_after = e2e_deployment.cli.get_str_output("instance_id")
    assert instance_id_after != instance_id_before, (
        f"Expected the GPU switch to replace the instance, but it is still {instance_id_after}. "
        "If terraform did not replace it, nothing below is actually testing a swap."
    )
    assert e2e_deployment.cli.get_str_output("deployment_id") == deployment_id_before, (
        "The deployment id changed across the swap; every SSM document name would change with it"
    )

    verify_file_exists_on_server(e2e_deployment, HOME_FLAG)
    verify_same_certificate_served(e2e_deployment, certificate_before)

    github_oauth_app.ensure_authenticated()
    github_oauth_app.verify_jupyterlab_accessible()

    verify_dir_exists_on_server(e2e_deployment, "/home/jovyan/external-ebs1")
    verify_dir_exists_on_server(e2e_deployment, "/home/jovyan/external-efs1")

    # Seed the external volumes now (they did not exist before this apply); apply #2 checks them.
    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "touch", EBS_FLAG])
    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "touch", EFS_FLAG])

    # `jd history` must have captured the terraform output of the apply that just ran: after a long
    # `jd up` it is the user's only window into what actually happened, and it has regressed silently
    # before. Asserted here, on a real multi-resource apply, rather than against a no-op one.
    history_result = e2e_deployment.cli.run_command(["jupyter-deploy", "history", "show", "-l", "50"])
    assert "Apply complete!" in history_result.stdout, "Expected 'Apply complete!' in history logs"
    assert "Outputs:" in history_result.stdout, "Expected 'Outputs:' section in history logs"


@pytest.mark.order(ORDER_MUTATING_GPU_PIXI + 1)
@pytest.mark.mutating
@pytest.mark.gpu
@skip_if_testvars_not_set(["JD_E2E_GPU_INSTANCE"])
def test_run_gpu_notebook(
    e2e_deployment: EndToEndDeployment,
    github_oauth_app: GitHubOAuth2ProxyApplication,
    gpu_instance_type: str,
    logged_user: str,
) -> None:
    """A notebook on the GPU instance sees the GPU through the driver stack.

    The end of a long chain that only a real GPU instance exercises: DLAMI selection, the NVIDIA
    driver on the host, the ``nvidia`` device reservation in compose, and CUDA visible to the
    kernel. Any link breaking leaves an instance that boots fine and bills at GPU rates while
    ``torch.cuda.is_available()`` is False.
    """
    actual_instance_type = e2e_deployment.get_str_variable_value("instance_type")
    assert actual_instance_type == gpu_instance_type, (
        f"Expected instance type {gpu_instance_type}, got {actual_instance_type}. Apply #1 did not take."
    )
    actual_package_manager = e2e_deployment.get_str_variable_value("jupyter_package_manager")
    assert actual_package_manager == "pixi", (
        f"Expected package manager 'pixi', got '{actual_package_manager}'. GPU tests need pixi for torch."
    )

    e2e_deployment.ensure_server_running()
    e2e_deployment.ensure_authorized([logged_user], "", [])
    github_oauth_app.ensure_authenticated()
    github_oauth_app.verify_jupyterlab_accessible()

    gpu_notebook = Path(__file__).parent / "notebooks" / "gpu_check.ipynb"
    server_path = upload_notebook(e2e_deployment, gpu_notebook, "e2e-test/gpu_check.ipynb")

    # torch via pixi takes ~90s; allow for network variability and poll less aggressively.
    run_notebook_in_jupyterlab(github_oauth_app.page, server_path, timeout_ms=300000, poll_interval_ms=5000)
    delete_notebook(e2e_deployment, server_path)

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "pixi", "list"])
    assert "torch" in result.stdout, f"Expected torch to have been installed by the notebook: {result.stdout}"

    # torch is enormous. Remove it so it is not carried into every later image build; a GPU user
    # installing it is what we needed to prove, not that it stays installed.
    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "pixi", "remove", "--pypi", "torch"])
    result = e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "pixi", "list"])
    assert "torch" not in result.stdout, f"Expected torch to have been removed: {result.stdout}"


@pytest.mark.order(ORDER_MUTATING_GPU_PIXI + 2)
@pytest.mark.mutating
@pytest.mark.gpu
def test_pixi_install_and_persist(
    e2e_deployment: EndToEndDeployment,
    github_oauth_app: GitHubOAuth2ProxyApplication,
    logged_user: str,
) -> None:
    """Packages a user installs from a notebook survive a server restart.

    The pixi manifest and lock live on the home volume, so a container restart re-syncs from
    them rather than starting clean. If it did not, a restart would silently discard everything
    the user had installed — and restarts happen for reasons the user did not choose.
    """
    actual_package_manager = e2e_deployment.get_str_variable_value("jupyter_package_manager")
    assert actual_package_manager == "pixi", f"Expected pixi, got '{actual_package_manager}'"

    e2e_deployment.ensure_server_running()
    e2e_deployment.ensure_authorized([logged_user], "", [])
    github_oauth_app.ensure_authenticated()
    github_oauth_app.verify_jupyterlab_accessible()

    notebook_path = Path(__file__).parent / "notebooks" / "pixi_install_libraries.ipynb"
    server_path = upload_notebook(e2e_deployment, notebook_path, "e2e-test/pixi_install_libraries.ipynb")
    run_notebook_in_jupyterlab(github_oauth_app.page, server_path, timeout_ms=120000)
    delete_notebook(e2e_deployment, server_path)

    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "restart"])
    e2e_deployment.ensure_server_running()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "pixi", "list"])
    assert "pytest" in result.stdout, f"Expected pytest to survive the server restart: {result.stdout}"
    assert "conda-build" in result.stdout, f"Expected conda-build to survive the server restart: {result.stdout}"


@pytest.mark.order(ORDER_MUTATING_GPU_PIXI + 3)
@pytest.mark.mutating
@pytest.mark.gpu
def test_pixi_environment_recovery(
    e2e_deployment: EndToEndDeployment,
    github_oauth_app: GitHubOAuth2ProxyApplication,
    logged_user: str,
) -> None:
    """A broken environment auto-recovers on restart, back to the base env.

    A user can uninstall JupyterLab itself from inside JupyterLab. Without recovery the app would
    never come back and the only route in would be SSM — so the startup script detects the
    failure and resets to the base environment. The second half of the assertion is the cost of
    that: recovery is a reset, so user packages are NOT preserved, and the test pins that
    honestly rather than pretending otherwise.
    """
    actual_package_manager = e2e_deployment.get_str_variable_value("jupyter_package_manager")
    assert actual_package_manager == "pixi", f"Expected pixi, got '{actual_package_manager}'"

    # NOTE: `pixi remove` is the correct way to break the environment — do not change this to
    # deleting files, which exercises a different (and unrealistic) failure.
    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "pixi", "remove", "--pypi", "jupyterlab"])
    e2e_deployment.cli.run_command(["jupyter-deploy", "server", "restart"])
    e2e_deployment.ensure_server_running()
    e2e_deployment.ensure_authorized([logged_user], "", [])

    github_oauth_app.ensure_authenticated()
    github_oauth_app.verify_jupyterlab_accessible()

    result = e2e_deployment.cli.run_command(["jupyter-deploy", "server", "exec", "--", "pixi", "list"])
    assert "jupyterlab" in result.stdout, f"Expected jupyterlab to be reinstalled by recovery: {result.stdout}"
    assert "pytest" not in result.stdout, f"Expected pytest to be gone after recovery: {result.stdout}"
    assert "conda-build" not in result.stdout, f"Expected conda-build to be gone after recovery: {result.stdout}"
