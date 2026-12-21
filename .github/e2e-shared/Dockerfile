# CI-optimized E2E image: extends the foundational image with Python deps,
# Playwright, and workspace code. Template-shared — base and eks-oidc tests run
# in the same image; the TEMPLATE build-arg selects the published-package
# pyproject for pypi-mode installs (see the pypi branch below).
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
# "pypi" installs published packages from PyPI using a template pyproject.
ARG INSTALL_MODE=workspace
# Install variant (only applies when INSTALL_MODE=pypi):
#   "release" (default) — renders pyproject.release.toml with placeholders
#   "canary" — renders pyproject.canary.toml: prod PyPI, template pinned to PKG_VERSION if set, harness from checkout
#   any other — renders pyproject.<variant>.toml with the release placeholders, e.g. jupyterlab's
#               "proxy-release" (client proxy pinned to PKG_VERSION from EXTRA_INDEX_URL)
ARG INSTALL_VARIANT=release
ARG PKG_VERSION=""
ARG EXTRA_INDEX_URL=https://test.pypi.org/simple/
# Template under test (only applies when INSTALL_MODE=pypi): selects which
# .github/e2e-<template>/pyproject.*.toml declares the published package.
#   "base"       — jupyter-deploy-tf-aws-ec2-base
#   "eks-oidc"   — jupyter-deploy-tf-aws-eks-oidc
#   "jupyterlab" — jupyter-deploy-tf-aws-ec2-jupyterlab
ARG TEMPLATE=base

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

# The pyproject templates (.github/e2e-<template>/pyproject.{release,canary}.toml)
# arrive with the full-source COPY above; TEMPLATE selects which template dir.

# Workspace mode: re-run uv sync to register editable packages (registers the
# package under test from local source — base AND eks-oidc are workspace members).
# Release mode: render template, uv sync (resolves everything including the
# published package under test from the configured index), then install Playwright.
#   release (and other) variants: sed-render placeholders from pyproject.<variant>.toml
#   canary variant: render {{PKG_PIN}} in pyproject.canary.toml to ==PKG_VERSION, or to nothing when unset
# Both variants install the pytest-jupyter-deploy harness from the checkout (path source in the pyproject),
# so its own workspace source for jupyter-deploy is stripped: uv rejects it outside a workspace.
RUN if [ "$INSTALL_MODE" = "pypi" ]; then \
        cd /workspace && \
        rm -rf .venv && \
        uv cache clean && \
        if [ "$INSTALL_VARIANT" = "canary" ]; then \
            sed -e "s|{{PKG_PIN}}|${PKG_VERSION:+==$PKG_VERSION}|g" \
                ".github/e2e-${TEMPLATE}/pyproject.canary.toml" > pyproject.toml; \
        else \
            sed -e "s|{{PKG_VERSION}}|${PKG_VERSION}|g" \
                -e "s|{{EXTRA_INDEX_URL}}|${EXTRA_INDEX_URL}|g" \
                ".github/e2e-${TEMPLATE}/pyproject.${INSTALL_VARIANT}.toml" > pyproject.toml; \
        fi && \
        # Strip workspace source — uv errors on it outside workspace context
        sed -i '/\[tool\.uv\.sources\.jupyter-deploy\]/,+1d' libs/pytest-jupyter-deploy/pyproject.toml && \
        # Drop the now-unused pyproject templates so the image ships no stale copies.
        rm -rf .github/e2e-base .github/e2e-eks-oidc && \
        uv sync && \
        { for i in 1 2 3; do .venv/bin/playwright install firefox && break; [ "$i" = 3 ] && exit 1; sleep 15; done; } && \
        ln -sf ~/.cache/ms-playwright/firefox-*/firefox/firefox ~/.local/bin/firefox; \
    else \
        cd /workspace && \
        rm -rf .github/e2e-base .github/e2e-eks-oidc && \
        uv sync --all-packages && \
        { for i in 1 2 3; do uv run playwright install firefox && break; [ "$i" = 3 ] && exit 1; sleep 15; done; } && \
        ln -sf ~/.cache/ms-playwright/firefox-*/firefox/firefox ~/.local/bin/firefox; \
    fi

CMD ["sleep", "infinity"]
