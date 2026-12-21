# CI-optimized E2E image for CLI release testing.
# Extends base image with Python deps, Playwright, and workspace code.
#
# Layer strategy (dep-first COPY):
#   1. Copy dependency manifests only → uv sync (cached when deps unchanged)
#   2. Install Playwright browsers (cached when version unchanged)
#   3. Copy full workspace source (cheap, changes every run)
#
# The base image is built from libs/pytest-jupyter-deploy (system packages, Terraform, AWS CLI).
# This image adds everything that `just e2e-sync` would normally install at runtime.

ARG BASE_IMAGE=jupyter-deploy-e2e:latest
FROM ${BASE_IMAGE}

# Install mode: "workspace" (default) installs from local source via uv sync.
# "pypi" installs the CLI from Test PyPI using a template pyproject.
ARG INSTALL_MODE=workspace
# Install variant (only applies when INSTALL_MODE=pypi):
#   "bare"      — CLI only, no AWS deps, no template
#   "aws"       — CLI with [aws] extra + base template from workspace
#   "aws-k8s"   — CLI with [aws,k8s] extras + base template from workspace
#   "aws-proxy" — CLI with [aws,proxy] extras (client proxy resolved from prod PyPI)
ARG INSTALL_VARIANT=aws
ARG PKG_VERSION=""
ARG EXTRA_INDEX_URL=https://test.pypi.org/simple/
# Index format for EXTRA_INDEX_URL. Empty = PEP-503 simple index (PyPI/Test PyPI).
# Set to "flat" when EXTRA_INDEX_URL points at a local wheel directory (e.g. file:///workspace/dist).
ARG INDEX_FORMAT=""

# --- Dependency layer (cached when pyproject.toml unchanged) ---
# Copy manifests and create stub files that hatchling validates (LICENSE, README.md).
# Stubs avoid copying actual content that would bust the cache on every edit.
# No uv.lock — resolve deps freely to match what users get on `pip install`.
USER root
COPY --chown=testuser:testuser pyproject.toml /workspace/
COPY --chown=testuser:testuser libs/jupyter-deploy/pyproject.toml /workspace/libs/jupyter-deploy/
COPY --chown=testuser:testuser libs/jupyter-deploy-client-proxy/pyproject.toml /workspace/libs/jupyter-deploy-client-proxy/
COPY --chown=testuser:testuser libs/jupyter-deploy-tf-aws-ec2-base/pyproject.toml /workspace/libs/jupyter-deploy-tf-aws-ec2-base/
COPY --chown=testuser:testuser libs/jupyter-deploy-tf-aws-ec2-jupyterlab/pyproject.toml /workspace/libs/jupyter-deploy-tf-aws-ec2-jupyterlab/
COPY --chown=testuser:testuser libs/jupyter-deploy-tf-aws-eks-oidc/pyproject.toml /workspace/libs/jupyter-deploy-tf-aws-eks-oidc/
COPY --chown=testuser:testuser libs/jupyter-infra-tf-aws-iam-ci/pyproject.toml /workspace/libs/jupyter-infra-tf-aws-iam-ci/
COPY --chown=testuser:testuser libs/pytest-jupyter-deploy/pyproject.toml /workspace/libs/pytest-jupyter-deploy/
RUN for lib in jupyter-deploy jupyter-deploy-client-proxy jupyter-deploy-tf-aws-ec2-base jupyter-deploy-tf-aws-ec2-jupyterlab jupyter-deploy-tf-aws-eks-oidc jupyter-infra-tf-aws-iam-ci pytest-jupyter-deploy; do \
        touch /workspace/libs/$lib/LICENSE /workspace/libs/$lib/README.md; \
    done && chown -R testuser /workspace/libs
USER testuser

RUN cd /workspace && uv sync --all-packages

# --- Playwright layer (cached when playwright version unchanged) ---
# Each `playwright install` retries 3 times: the browser download is a network fetch.
RUN cd /workspace && { for i in 1 2 3; do uv run playwright install firefox && break; [ "$i" = 3 ] && exit 1; sleep 15; done; } && \
    mkdir -p ~/.local/bin && \
    ln -sf ~/.cache/ms-playwright/firefox-*/firefox/firefox ~/.local/bin/firefox

# --- Source code layer (changes every run, but cheap) ---
USER root
COPY --chown=testuser:testuser . /workspace/
USER testuser

# Copy template pyproject files for release mode.
COPY --chown=testuser:testuser .github/e2e-cli/pyproject.bare.toml /workspace/.github/e2e-cli/pyproject.bare.toml
COPY --chown=testuser:testuser .github/e2e-cli/pyproject.aws.toml /workspace/.github/e2e-cli/pyproject.aws.toml
COPY --chown=testuser:testuser .github/e2e-cli/pyproject.aws-k8s.toml /workspace/.github/e2e-cli/pyproject.aws-k8s.toml
COPY --chown=testuser:testuser .github/e2e-cli/pyproject.aws-proxy.toml /workspace/.github/e2e-cli/pyproject.aws-proxy.toml

# Workspace mode: re-run uv sync to register editable packages.
# Release mode: render template, uv sync (resolves the CLI from the configured index),
# then install Playwright.
#   bare variant:      CLI from Test PyPI, plugin from workspace, no AWS deps
#   aws variant:       CLI[aws] from Test PyPI, base template + plugin from workspace
#   aws-k8s variant:   CLI[aws,k8s] from Test PyPI, base + EKS OIDC templates + plugin from workspace
#   aws-proxy variant: CLI[aws,proxy] from Test PyPI, plugin from workspace, proxy from prod PyPI
RUN if [ "$INSTALL_MODE" = "pypi" ]; then \
        cd /workspace && \
        rm -rf .venv && \
        uv cache clean && \
        if [ -n "$INDEX_FORMAT" ]; then INDEX_FORMAT_LINE="format = \"${INDEX_FORMAT}\""; else INDEX_FORMAT_LINE=""; fi && \
        sed -e "s|{{PKG_VERSION}}|${PKG_VERSION}|g" \
            -e "s|{{EXTRA_INDEX_URL}}|${EXTRA_INDEX_URL}|g" \
            -e "s|{{INDEX_FORMAT_LINE}}|${INDEX_FORMAT_LINE}|g" \
            .github/e2e-cli/pyproject.${INSTALL_VARIANT}.toml > pyproject.toml && \
        rm -f .github/e2e-cli/pyproject.bare.toml .github/e2e-cli/pyproject.aws.toml .github/e2e-cli/pyproject.aws-k8s.toml .github/e2e-cli/pyproject.aws-proxy.toml && \
        # Strip workspace sources — uv errors on them outside workspace context
        sed -i '/\[tool\.uv\.sources\.jupyter-deploy\]/,+1d' libs/pytest-jupyter-deploy/pyproject.toml && \
        sed -i '/\[tool\.uv\.sources\.\(jupyter-deploy\|pytest-jupyter-deploy\)\]/,+1d' libs/jupyter-deploy-tf-aws-ec2-base/pyproject.toml && \
        sed -i '/\[tool\.uv\.sources\.\(jupyter-deploy\|pytest-jupyter-deploy\)\]/,+1d' libs/jupyter-deploy-tf-aws-ec2-jupyterlab/pyproject.toml && \
        sed -i '/\[tool\.uv\.sources\.\(jupyter-deploy\|pytest-jupyter-deploy\)\]/,+1d' libs/jupyter-deploy-tf-aws-eks-oidc/pyproject.toml && \
        uv sync && \
        { for i in 1 2 3; do .venv/bin/playwright install firefox && break; [ "$i" = 3 ] && exit 1; sleep 15; done; } && \
        ln -sf ~/.cache/ms-playwright/firefox-*/firefox/firefox ~/.local/bin/firefox; \
    else \
        cd /workspace && \
        rm -f .github/e2e-cli/pyproject.bare.toml .github/e2e-cli/pyproject.aws.toml .github/e2e-cli/pyproject.aws-k8s.toml .github/e2e-cli/pyproject.aws-proxy.toml && \
        uv sync --all-packages; \
    fi

CMD ["sleep", "infinity"]
