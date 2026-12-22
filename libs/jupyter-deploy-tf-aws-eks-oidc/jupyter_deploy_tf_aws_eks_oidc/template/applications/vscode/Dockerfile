ARG CLAUDE_CODE_VERSION
ARG CODEX_VERSION
ARG SSH_SERVER_IMAGE

# Coding agent CLIs. The npm packages wrap native binaries but need a newer node
# than trixie ships, so install them here and copy the prefix (plus node, for the
# codex launcher) into the final image.
FROM node:22-trixie-slim AS ai-clis
ARG CLAUDE_CODE_VERSION
ARG CODEX_VERSION
RUN test -n "$CLAUDE_CODE_VERSION" && test -n "$CODEX_VERSION" && \
    npm install -g --prefix /opt/ai-clis \
      "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
      "@openai/codex@${CODEX_VERSION}" && \
    npm cache clean --force

# The SSH server the editors connect to, published as an image to copy the binary from.
FROM ${SSH_SERVER_IMAGE} AS ssh-server

FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim
ARG CODEX_PROFILE_PREFIX
ARG CODEX_MODEL_PATTERNS

USER root

# git for the editor and the coding agents' repo awareness; procps (ps) for the
# Codex TUI, which tracks its background app-server by pid; curl for the editor's
# download of its remote server on first connect (tar and libstdc++ come with the base).
# openssl verifies the signature of the Kiro Crew release; tini is the first process
# of a Kiro Crew card (kirocrew-start.py).
RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y --no-install-recommends curl git openssl procps tini && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash jovyan

COPY --from=ssh-server /remote-access-server /usr/local/bin/remote-access-server

# Installed outside /home/jovyan, which the data volume mounts over. Both CLIs
# reach Bedrock with the workspace's EKS Pod Identity credentials; the region and
# inference profile prefix come from the WorkspaceTemplate env.
COPY --from=ai-clis /usr/local/bin/node /usr/local/bin/node
COPY --from=ai-clis /opt/ai-clis /opt/ai-clis
RUN ln -s /opt/ai-clis/bin/claude /usr/local/bin/claude && \
    ln -s /opt/ai-clis/bin/codex /usr/local/bin/codex
COPY claude-managed-settings.json /etc/claude-code/managed-settings.json
COPY codex-config.toml /etc/codex/config.toml
# Codex's model is pinned at build from the installed release's catalog so it follows the pinned
# version and the models IAM allows; the script documents the placeholder and failure cases.
COPY pick-codex-model.py /tmp/pick-codex-model.py
RUN python3 /tmp/pick-codex-model.py "$CODEX_PROFILE_PREFIX" "$CODEX_MODEL_PATTERNS" /etc/codex/config.toml workspace_ && \
    rm /tmp/pick-codex-model.py

RUN chmod -R a+r /etc/claude-code /etc/codex

# Kiro Crew is not in the image: a Kiro Crew card installs this release onto its home volume
# at its first start (kirocrew-start.py). kirocrew-install runs Kiro Crew's own installer,
# which verifies the release's signed manifest and the SHA-256 of what it downloads. The
# installer comes from the release tag and is checked here, as the copy the download site
# serves changes between releases. Bump the version and the checksum together.
ARG KIROCREW_VERSION=0.16.1
ARG KIROCREW_INSTALLER_SHA256=fb6a8b9ff063d82d37a59ac1cad927b7007ebfcbd23a3869e4a31447406b5fb9
RUN mkdir -p /opt/kirocrew && \
    curl -fsSL -o /opt/kirocrew/cli.sh \
      "https://raw.githubusercontent.com/kirodotdev/KiroCrew/v${KIROCREW_VERSION}/cli.sh" && \
    echo "${KIROCREW_INSTALLER_SHA256}  /opt/kirocrew/cli.sh" | sha256sum -c - && \
    printf '#!/bin/sh\nexec sh /opt/kirocrew/cli.sh --version %s "$@"\n' "${KIROCREW_VERSION}" \
      > /usr/local/bin/kirocrew-install && \
    chmod 0755 /usr/local/bin/kirocrew-install

COPY workspace-entrypoint.sh kirocrew-start.py /usr/local/bin/
RUN chmod +x /usr/local/bin/workspace-entrypoint.sh /usr/local/bin/kirocrew-start.py
# The entrypoint names the uid the template assigns (see workspace-entrypoint.sh), so
# every user may edit passwd and group. A name grants nothing, as the kernel checks
# numeric ids only; the risk is a root entry with a known password followed by su.
# The workspace template already refuses that: its locked security contexts set
# allowPrivilegeEscalation false, which makes the kernel ignore setuid bits, drop
# every capability and forbid uid 0 (charts/workspace-defaults). Stripping the
# setuid and setgid bits keeps the image safe wherever else it runs.
RUN chmod a+w /etc/passwd /etc/group \
    && find / -xdev -perm /6000 -type f -exec chmod a-s {} +

WORKDIR /home/jovyan
USER jovyan
ENV HOME=/home/jovyan

# Loopback only: the ws-proxy sidecar is the one client. The host key persists in
# /home/jovyan/.ssh on the workspace volume, so a restart keeps the fingerprint.
# The template picks the uid (see workspace-entrypoint.sh); jovyan only owns the build.
ENTRYPOINT ["/usr/local/bin/workspace-entrypoint.sh", "/usr/local/bin/remote-access-server", "--port", "2222"]
