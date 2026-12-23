ARG CLAUDE_CODE_VERSION
ARG CODEX_VERSION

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

FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim
ARG CODEX_PROFILE_PREFIX
ARG CODEX_MODEL_PATTERNS
ARG CODEX_UNAVAILABLE_MODELS

USER root

# git for the coding agents' repo awareness; procps (ps) for the Codex TUI,
# which tracks its background app-server by pid.
RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y --no-install-recommends git procps && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

RUN useradd -m -s /bin/bash jovyan

RUN mkdir -p /etc/jupyter
COPY jupyter_server_config.py /etc/jupyter/

# Two seed environments: shared cards run real-time collaboration (jupyter-server-documents),
# private cards do not install it. jupyter-start.sh picks one from JUPYTER_RTC_ENABLED, which
# the card pins. The private seed only needs its lock: the home volume syncs its own venv.
RUN mkdir -p /opt/uv/jupyter /opt/uv/jupyter-private
COPY pyproject.toml /opt/uv/jupyter/pyproject.toml
RUN uv sync --directory /opt/uv/jupyter
COPY pyproject-private.toml /opt/uv/jupyter-private/pyproject.toml
RUN uv lock --directory /opt/uv/jupyter-private
# Turns off real-time collaboration in the frontend of a home seeded with it (see jupyter-start.sh).
COPY rtc-off /opt/jupyter/rtc-off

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
# version and the models IAM allows, skipping those the plan found the account cannot call
# (engine/workspace_bedrock.tf); the script documents the placeholder and failure cases.
COPY pick-codex-model.py /tmp/pick-codex-model.py
RUN python3 /tmp/pick-codex-model.py "$CODEX_PROFILE_PREFIX" "$CODEX_MODEL_PATTERNS" "$CODEX_UNAVAILABLE_MODELS" /etc/codex/config.toml workspace_ && \
    rm /tmp/pick-codex-model.py

COPY jupyter-start.sh /usr/local/bin/
COPY jupyter-reset.sh /usr/local/bin/
COPY jupyter-rtc.sh /usr/local/bin/
COPY workspace-entrypoint.sh /usr/local/bin/

RUN chmod -R a+r /opt/uv
RUN chmod -R a+rX /opt/jupyter
RUN chmod a+r /usr/local/bin/jupyter-rtc.sh
RUN chmod -R a+r /etc/jupyter /etc/claude-code /etc/codex
RUN chmod +x /usr/local/bin/jupyter-start.sh
RUN chmod +x /usr/local/bin/jupyter-reset.sh
RUN chmod +x /usr/local/bin/workspace-entrypoint.sh
# The entrypoint names the uid the template assigns (see workspace-entrypoint.sh), so
# every user may edit passwd and group. A name grants nothing, as the kernel checks
# numeric ids only; the risk is a root entry with a known password followed by su.
# The workspace template already refuses that: its locked security contexts set
# allowPrivilegeEscalation false, which makes the kernel ignore setuid bits, drop
# every capability and forbid uid 0 (charts/workspace-defaults). Stripping the
# setuid and setgid bits keeps the image safe wherever else it runs.
RUN chmod a+w /etc/passwd /etc/group \
    && find / -xdev -perm /6000 -type f -exec chmod a-s {} +
RUN chown -R jovyan:jovyan /home/jovyan

WORKDIR /home/jovyan
USER jovyan
ENV HOME=/home/jovyan

# The template picks the uid (see workspace-entrypoint.sh); jovyan only owns the build.
ENTRYPOINT ["/usr/local/bin/workspace-entrypoint.sh", "/usr/local/bin/jupyter-start.sh"]
