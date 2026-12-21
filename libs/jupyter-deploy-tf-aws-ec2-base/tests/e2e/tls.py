"""Check that an instance replacement keeps serving the TLS certificate the deployment already had.

A replacement instance restores the certificate from the certs secret. When it serves a different one
instead, it requested a new one from Let's Encrypt, and a few swaps a week then exhaust the
per-domain limit and leave `jd up` waiting on a certificate that never comes (#525).
"""

import ssl
from urllib.parse import urlparse

from pytest_jupyter_deploy.deployment import EndToEndDeployment


def served_certificate(e2e_deployment: EndToEndDeployment) -> str:
    """The PEM certificate the app's domain presents right now."""
    host = urlparse(e2e_deployment.cli.get_jupyterlab_url()).hostname
    assert host, "Could not resolve the app's host name"
    return ssl.get_server_certificate((host, 443), timeout=30)


def verify_same_certificate_served(e2e_deployment: EndToEndDeployment, certificate_before: str) -> None:
    assert served_certificate(e2e_deployment) == certificate_before, (
        "The replacement instance serves a new TLS certificate instead of restoring it from the AWS secret"
    )
