"""AWS helpers for the EC2 template suites, one module per concern.

Deliberately re-exports nothing. Each module imports ``boto3`` at module scope, so a re-export here
would pull that SDK into every ``pytest_jupyter_deploy.aws`` import and break the bare-install
isolation the plugin entry point relies on. Import the specific module instead::

    from pytest_jupyter_deploy.aws.storage import released_storage

Same rule as :mod:`pytest_jupyter_deploy.auth_sidecars` and :mod:`pytest_jupyter_deploy.kubernetes`.
"""
