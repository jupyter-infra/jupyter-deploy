# List all available commands
default:
    @just --list

# Scan the full git history for committed secrets (same check as CI)
secret-scan:
    gitleaks git . --log-opts="--all" --redact --verbose

# Run all linting and formatting tools
lint:
    uv run ruff format
    uv run ruff check --preview --fix
    uv run mypy
    terraform fmt -recursive -write=true
    uv run yamllint .

# Bump a release target's version (target: cli|plugin|proxy|base-template|eks-oidc-template|jupyterlab-template; bump: patch|minor|major or an explicit version)
update-version target bump="patch":
    uv run python scripts/update_version.py {{target}} {{bump}}
    uv lock

# Generate CLI reference docs from Typer app
docs-cli-ref:
    uv run python scripts/generate_cli_ref.py docs/source/reference

# Verify the committed CLI reference docs are in sync with the CLI
docs-verify:
    uv run python scripts/verify_docs.py

# Build documentation locally
docs-build: docs-cli-ref
    cd docs && uv run sphinx-build -b html source build

# Serve documentation locally for preview
docs-serve: docs-build
    cd docs && uv run python -m http.server 8000 --directory build

# Serve documentation on all interfaces (for remote access)
docs-serve-host: docs-build
    @echo "Serving at http://$(hostname):8000"
    cd docs && uv run python -m http.server 8000 --bind 0.0.0.0 --directory build

# Generate architecture diagrams from d2 sources
# d2 sources:  diagrams/<template>/*.d2
# SVG outputs: docs/source/templates/<template>/diagrams/*.svg
docs-diagrams:
    #!/usr/bin/env bash
    set -euo pipefail
    declare -A TEMPLATE_OUTPUT=(
        ["aws-base-template"]="docs/source/templates/aws-base-template/diagrams"
        ["aws-eks-oidc-template"]="docs/source/templates/aws-eks-oidc-template/diagrams"
        ["aws-ec2-jupyterlab-template"]="docs/source/templates/aws-ec2-jupyterlab-template/diagrams"
    )
    for template_dir in diagrams/*/; do
        [ -d "$template_dir" ] || continue
        template=$(basename "$template_dir")
        output_dir="${TEMPLATE_OUTPUT[$template]:-}"
        if [ -z "$output_dir" ]; then
            echo "Warning: no output mapping for diagrams/$template, skipping"
            continue
        fi
        mkdir -p "$output_dir"
        for f in "$template_dir"*.d2; do
            [ -f "$f" ] || continue
            name=$(basename "$f" .d2)
            echo "Generating $template/$name.svg..."
            d2 "$f" "$output_dir/$name.svg"
        done
    done
    echo "Done."

# Run unit tests (all packages; excludes e2e + functional)
unit-test:
    uv run pytest

# Run the client-proxy functional tests (no cloud resources).
# prepend import-mode puts tests/functional on sys.path so sibling `from harness import ...`
# resolves without a package or a sys.path shim.
functional-test:
    uv run pytest -c pyproject.toml --import-mode=prepend libs/jupyter-deploy-client-proxy/tests/functional

# Detect container tool (finch or docker)
container-tool := `command -v finch >/dev/null 2>&1 && echo "finch" || echo "docker"`

# Host user UID/GID for running containers with correct permissions
export HOST_UID := `id -u`
export HOST_GID := `id -g`

# E2E image configuration (template-independent, vended by pytest-jupyter-deploy)
e2e-image-dir := `uv run python -c "from pytest_jupyter_deploy.image import IMAGE_PATH; print(IMAGE_PATH)"`
e2e-compose-file := e2e-image-dir + "/docker-compose.yml"
e2e-container-name := "jupyter-deploy-e2e"
e2e-image-tag := "latest"

# Default template for E2E tests
default-template := "tf-aws-ec2-base"

# Start E2E container in background (always builds to ensure correct UID/GID)
# Usage: just e2e-up [no-cache=true]
e2e-up no_cache="false":
    #!/usr/bin/env bash
    set -euo pipefail

    echo "Building and starting E2E container with correct UID/GID (HOST_UID={{HOST_UID}}, HOST_GID={{HOST_GID}})..."
    mkdir -p {{justfile_directory()}}/test-results
    mkdir -p {{justfile_directory()}}/.auth

    # Update .env file with current values
    sed -i 's/^HOST_UID=.*/HOST_UID={{HOST_UID}}/' {{justfile_directory()}}/.env
    sed -i 's/^HOST_GID=.*/HOST_GID={{HOST_GID}}/' {{justfile_directory()}}/.env
    # Set Dockerfile path for compose (finch/nerdctl reads vars from .env, not process env)
    if grep -q '^E2E_DOCKERFILE=' {{justfile_directory()}}/.env; then
        sed -i 's|^E2E_DOCKERFILE=.*|E2E_DOCKERFILE={{e2e-image-dir}}/Dockerfile|' {{justfile_directory()}}/.env
    else
        echo 'E2E_DOCKERFILE={{e2e-image-dir}}/Dockerfile' >> {{justfile_directory()}}/.env
    fi
    # Resolve AWS_REGION from env or AWS config (must not be empty — SDK treats "" as valid)
    _AWS_REGION="${AWS_REGION:-$(aws configure get region 2>/dev/null || echo "")}"
    if [ -n "$_AWS_REGION" ]; then
        if grep -q '^AWS_REGION=' {{justfile_directory()}}/.env; then
            sed -i "s|^AWS_REGION=.*|AWS_REGION=$_AWS_REGION|" {{justfile_directory()}}/.env
        else
            echo "AWS_REGION=$_AWS_REGION" >> {{justfile_directory()}}/.env
        fi
    fi

    if [ "{{no_cache}}" = "true" ]; then
        echo "Building with --no-cache..."
        {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} build --no-cache
    else
        {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} build
    fi

    mkdir -p ~/.kube  # must exist before compose up; Docker creates missing bind-mount sources as root
    mkdir -p ~/.terraform.d/plugin-cache  # same: bind-mounted at the identical path in the container
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} up -d e2e
    echo "E2E container started. Syncing latest code..."
    just e2e-sync
    echo "✓ E2E container ready"

# Stop E2E container
e2e-down:
    @echo "Stopping E2E container..."
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} down

# Sync project files to E2E container (for iterating without building image)
# NOTE: If you're not seeing your changes, use 'just e2e-build' instead
e2e-sync:
    #!/usr/bin/env bash
    set -euo pipefail

    # Check if container is running
    if ! ({{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} ps e2e) | grep -qE "(Up|running)"; then
        echo "Error: E2E container is not running. Start it with: just e2e-up"
        exit 1
    fi

    echo "Syncing project files to E2E container..."

    # Copy project files to container (excluding .venv, project directories, and build artifacts)
    {{container-tool}} exec {{e2e-container-name}} bash -c "
        echo 'Removing old .venv...'
        rm -rf /workspace/.venv

        echo 'Copying project files...'
        # We'll use the container tool to copy files
    "

    # Use tar to copy files efficiently (excluding project directories which are mounted)
    echo "Copying files from host to container..."
    cd {{justfile_directory()}} && \
    tar --exclude='.venv' \
        --exclude='__pycache__' \
        --exclude='*.pyc' \
        --exclude='.pytest_cache' \
        --exclude='test-results' \
        --exclude='.git' \
        --exclude='.ruff_cache' \
        --exclude='.mypy_cache' \
        --exclude='sandbox*' \
        --exclude='.auth' \
        -cf - . | \
    {{container-tool}} exec -i {{e2e-container-name}} tar -xf - -C /workspace

    echo "Running uv sync..."
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} exec e2e bash -c "cd /workspace && uv sync --all-packages"

    echo "Installing Playwright browsers..."
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} exec e2e bash -c "cd /workspace && uv run playwright install firefox"

    # Make Playwright's Firefox discoverable by Python's webbrowser module (used by `jd open`)
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} exec e2e bash -c "mkdir -p ~/.local/bin && ln -sf ~/.cache/ms-playwright/firefox-*/firefox/firefox ~/.local/bin/firefox"

    echo "✓ E2E container synced successfully"

# Run E2E tests in containerized environment
# Usage: just test-e2e [project-dir] [test-filter] [options]
# Options: comma-separated key=value pairs (e.g., mutate=true,ci-dir=sandbox-ci)
#
# Browser-auth tests require ci-dir=<ci-project> (provides bot credentials for automated 2FA).
# Restore the CI project first: just ci-restore sandbox-ci
#
# Example: just test-e2e sandbox2 "" ci-dir=sandbox-ci                 # all non-mutating tests (browser auth)
# Example: just test-e2e sandbox2 test_users ci-dir=sandbox-ci         # specific test
# Example: just test-e2e sandbox2 "" mutate=true,ci-dir=sandbox-ci     # with mutating tests
# Example: just test-e2e sandbox2 test_configuration                   # config-only (no ci-dir needed)
# Example: just test-e2e sandbox2 "" log-level=debug,ci-dir=sandbox-ci # with debug logging
test-e2e project_dir="sandbox-e2e" test_filter="" options="" template=default-template:
    #!/usr/bin/env bash
    set -euo pipefail


    # Track override file for cleanup
    OVERRIDE_FILE=""

    # Cleanup function
    cleanup() {
        [ -n "$OVERRIDE_FILE" ] && [ -f "$OVERRIDE_FILE" ] && rm -f "$OVERRIDE_FILE"
    }

    # Ensure cleanup on exit
    trap cleanup EXIT

    # Determine if this is a deployment from scratch
    # A project dir that doesn't exist or is empty triggers fresh deploy mode.
    # Only sandbox-* directories are eligible (avoids accidental deploys).
    IS_DEPLOYMENT_FROM_SCRATCH="false"
    case "{{project_dir}}" in
        sandbox-*)
            if [ -d "{{project_dir}}" ] && [ -n "$(ls -A {{project_dir}} 2>/dev/null)" ]; then
                IS_DEPLOYMENT_FROM_SCRATCH="false"
                echo "Mode: Test existing project ({{project_dir}})"
            else
                IS_DEPLOYMENT_FROM_SCRATCH="true"
                mkdir -p "{{project_dir}}"
                echo "Mode: Deploy from scratch ({{project_dir}})"
            fi
            ;;
        *)
            if [ ! -d "{{project_dir}}" ]; then
                echo "Error: Project directory '{{project_dir}}' does not exist"
                exit 1
            fi
            echo "Mode: Test existing project ({{project_dir}})"
            ;;
    esac

    # Always mount project directory dynamically
    echo "Mounting project directory: {{project_dir}}"

    # Create test-results and .auth directories
    mkdir -p "{{justfile_directory()}}/test-results"
    mkdir -p "{{justfile_directory()}}/.auth"
    echo "Cleaning old test artifacts..."
    rm -rf "{{justfile_directory()}}/test-results"/*

    # Update .env file with current values
    sed -i 's/^HOST_UID=.*/HOST_UID={{HOST_UID}}/' {{justfile_directory()}}/.env
    sed -i 's/^HOST_GID=.*/HOST_GID={{HOST_GID}}/' {{justfile_directory()}}/.env
    if grep -q '^E2E_DOCKERFILE=' {{justfile_directory()}}/.env; then
        sed -i 's|^E2E_DOCKERFILE=.*|E2E_DOCKERFILE={{e2e-image-dir}}/Dockerfile|' {{justfile_directory()}}/.env
    else
        echo 'E2E_DOCKERFILE={{e2e-image-dir}}/Dockerfile' >> {{justfile_directory()}}/.env
    fi
    # Resolve AWS_REGION from env or AWS config (must not be empty — SDK treats "" as valid)
    _AWS_REGION="${AWS_REGION:-$(aws configure get region 2>/dev/null || echo "")}"
    if [ -n "$_AWS_REGION" ]; then
        if grep -q '^AWS_REGION=' {{justfile_directory()}}/.env; then
            sed -i "s|^AWS_REGION=.*|AWS_REGION=$_AWS_REGION|" {{justfile_directory()}}/.env
        else
            echo "AWS_REGION=$_AWS_REGION" >> {{justfile_directory()}}/.env
        fi
    fi

    # Parse skip-sync, ci-dir, and image from options early (needed before compose up)
    SKIP_SYNC="false"
    CI_DIR=""
    IMAGE="jupyter-deploy-e2e-base:latest"
    OPTIONS_STR_EARLY="{{options}}"
    if echo "$OPTIONS_STR_EARLY" | grep -q "skip-sync=true"; then
        SKIP_SYNC="true"
    fi
    if echo "$OPTIONS_STR_EARLY" | grep -qE "ci-dir="; then
        CI_DIR=$(echo "$OPTIONS_STR_EARLY" | grep -oE "ci-dir=[^,]+" | cut -d'=' -f2)
        if [ ! -d "$CI_DIR" ]; then
            echo "Error: CI directory '$CI_DIR' does not exist"
            exit 1
        fi
        echo "CI directory: $CI_DIR"
    fi
    if echo "$OPTIONS_STR_EARLY" | grep -qE "image="; then
        IMAGE=$(echo "$OPTIONS_STR_EARLY" | grep -oE "image=[^,]+" | cut -d'=' -f2)
    fi

    # Create temporary override file to mount the project directory, test-results,
    # optionally CI dir, and image override for pre-built CI images.
    OVERRIDE_FILE="{{justfile_directory()}}/docker-compose.e2e-override.yml"
    {
        echo "services:"
        echo "  e2e:"
        if [ "$SKIP_SYNC" = "true" ]; then
            echo "    image: $IMAGE"
        fi
        echo "    volumes:"
        echo "      - ./{{project_dir}}:/workspace/{{project_dir}}"
        echo "      - ./test-results:/workspace/test-results"
        if [ -n "$CI_DIR" ]; then
            echo "      - ./${CI_DIR}:/workspace/${CI_DIR}"
        fi
    } > "$OVERRIDE_FILE"

    if [ "$SKIP_SYNC" = "true" ]; then
        echo "Using pre-built image: $IMAGE"
    fi

    # Stop and restart container with new mounts (ensures clean mount state)
    echo "Restarting E2E container with project mount..."
    mkdir -p ~/.kube  # must exist before compose up; Docker creates missing bind-mount sources as root
    mkdir -p ~/.terraform.d/plugin-cache  # same: bind-mounted at the identical path in the container
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} down
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} -f "$OVERRIDE_FILE" up -d --no-build

    if [ "$SKIP_SYNC" != "true" ]; then
        # Re-sync files after restart (container loses synced files when restarted)
        echo "Re-syncing project files after mount..."
        just e2e-sync
    else
        echo "Skipping e2e-sync (using pre-built image)"
    fi

    # Check if container is running
    if ! {{container-tool}} ps --filter "name={{e2e-container-name}}" --format "{{{{.Status}}}}" | grep -q "Up"; then
        echo "Error: E2E container is not running. Start it with: just e2e-up"
        [ -n "$OVERRIDE_FILE" ] && rm -f "$OVERRIDE_FILE"
        exit 1
    fi

    # Verify test-results directory is writable (detect stale mount)
    echo "Verifying test-results directory is writable..."
    if ! {{container-tool}} exec {{e2e-container-name}} bash -c "touch /workspace/test-results/.mount-check && rm /workspace/test-results/.mount-check" 2>/dev/null; then
        echo "Error: test-results directory is not writable (stale mount detected)"
        echo ""
        echo "This happens when test-results was deleted while the container was running."
        echo "To fix: just e2e-down && just e2e-up"
        [ -n "$OVERRIDE_FILE" ] && rm -f "$OVERRIDE_FILE"
        exit 1
    fi
    echo "✓ test-results directory is writable"

    # Build the pytest command based on deployment mode
    # Resolve E2E tests directory: try jupyter-deploy-<template> first, then jupyter-infra-<template>
    if [ -d "libs/jupyter-deploy-{{template}}/tests/e2e" ]; then
        E2E_TESTS_DIR="libs/jupyter-deploy-{{template}}/tests/e2e"
    elif [ -d "libs/jupyter-infra-{{template}}/tests/e2e" ]; then
        E2E_TESTS_DIR="libs/jupyter-infra-{{template}}/tests/e2e"
    else
        echo "Error: Could not find E2E tests directory for template '{{template}}'"
        echo "Looked in: libs/jupyter-deploy-{{template}}/tests/e2e"
        echo "       and: libs/jupyter-infra-{{template}}/tests/e2e"
        exit 1
    fi
    # Default marker (can be overridden with marker= option)
    MARKER="e2e"
    if echo "{{options}}" | grep -qE "marker="; then
        MARKER=$(echo "{{options}}" | grep -oE "marker=[^,]+" | cut -d'=' -f2)
    fi

    if [ "$IS_DEPLOYMENT_FROM_SCRATCH" = "true" ]; then
        # Deploy from scratch - don't pass --e2e-existing-project (uses default config "base").
        # --e2e-project-dir must be passed too: without it the fixture deploys into the fixed
        # `sandbox-e2e` default regardless of the directory mounted above, so asking for another
        # sandbox-* dir would be silently ignored.
        PYTEST_ARGS="$E2E_TESTS_DIR -m \"$MARKER\" --e2e-tests-dir=$E2E_TESTS_DIR --e2e-project-dir={{project_dir}}"
    else
        # Use existing project
        PYTEST_ARGS="$E2E_TESTS_DIR -m \"$MARKER\" --e2e-tests-dir=$E2E_TESTS_DIR --e2e-existing-project={{project_dir}}"
    fi

    # Add test filter if provided
    if [ -n "{{test_filter}}" ]; then
        PYTEST_ARGS="$PYTEST_ARGS -k \"{{test_filter}}\""
    fi

    # Default log level
    LOG_LEVEL="INFO"

    # Parse options (comma-separated key=value pairs)
    OPTIONS_STR="{{options}}"
    if [ -n "$OPTIONS_STR" ]; then
        echo "Options: $OPTIONS_STR"

        # List of recognized options (for validation)
        RECOGNIZED_OPTIONS="mutate destroy full-deploy log-level ci-dir skip-sync marker image"

        # Validate all options are recognized
        IFS=',' read -ra OPTS <<< "$OPTIONS_STR"
        for opt in "${OPTS[@]}"; do
            # Extract key from key=value
            opt_key=$(echo "$opt" | cut -d'=' -f1)
            if ! echo "$RECOGNIZED_OPTIONS" | grep -qw "$opt_key"; then
                echo "Error: Unrecognized option '$opt_key'"
                echo "Recognized options: $RECOGNIZED_OPTIONS"
                exit 1
            fi
        done

        # Check if destroy=true is used with existing project
        if echo "$OPTIONS_STR" | grep -q "destroy=true"; then
            if [ "$IS_DEPLOYMENT_FROM_SCRATCH" = "false" ]; then
                echo "Error: destroy=true cannot be used when testing against an existing project"
                echo "The destroy option only applies to deployments from scratch (e.g., sandbox-e2e)"
                echo ""
                echo "To destroy an existing project, manually run:"
                echo "  cd {{project_dir}} && jd down -y"
                exit 1
            fi
        fi

        # Parse mutate=true option
        if echo "$OPTIONS_STR" | grep -q "mutate=true"; then
            PYTEST_ARGS="$PYTEST_ARGS --with-mutating-cases"
            echo "  - mutating tests: enabled"
        fi

        # Parse full-deploy=true option
        if echo "$OPTIONS_STR" | grep -q "full-deploy=true"; then
            PYTEST_ARGS="$PYTEST_ARGS --with-full-deployment"
            echo "  - full deployment tests: enabled"
        fi

        # Parse destroy=true option
        if echo "$OPTIONS_STR" | grep -q "destroy=true"; then
            PYTEST_ARGS="$PYTEST_ARGS --destroy-after"
            echo "  - destroy after tests: enabled"
        fi

        # Parse log-level option
        if echo "$OPTIONS_STR" | grep -qE "log-level=(info|debug|warning|error)"; then
            LOG_LEVEL=$(echo "$OPTIONS_STR" | grep -oE "log-level=(info|debug|warning|error)" | cut -d'=' -f2 | tr '[:lower:]' '[:upper:]')
            echo "  - log level: $LOG_LEVEL"
        fi

        # Parse ci-dir option (provides bot credentials for automated 2FA browser auth)
        if [ -n "$CI_DIR" ]; then
            PYTEST_ARGS="$PYTEST_ARGS --ci-dir $CI_DIR"
            echo "  - bot-credential auth: enabled (ci-dir=$CI_DIR)"
        fi

        # Parse skip-sync option (use pre-built image, skip e2e-sync)
        if echo "$OPTIONS_STR" | grep -q "skip-sync=true"; then
            SKIP_SYNC="true"
            echo "  - skip-sync: enabled (using pre-built image)"
        fi
    fi

    # Add common pytest options
    PYTEST_ARGS="$PYTEST_ARGS --screenshot only-on-failure --verbose --browser firefox --log-cli-level=$LOG_LEVEL"

    # When using a pre-built image (skip-sync), activate the venv directly to
    # preserve installed packages (e.g. release-mode Test PyPI versions).
    # `uv run` would sync the workspace and overwrite them.
    if [ "$SKIP_SYNC" = "true" ]; then
        PYTEST_CMD=". .venv/bin/activate && pytest"
    else
        PYTEST_CMD="uv run pytest"
    fi

    echo "Running E2E tests for project: {{project_dir}}"
    echo "Test filter: {{test_filter}}"
    echo "================================================"

    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} exec -e PYTHONUNBUFFERED=1 e2e bash -c "cd /workspace && xvfb-run --auto-servernum bash -c '$PYTEST_CMD $PYTEST_ARGS'"

# Clean up test artifacts and remove image
clean-e2e:
    rm -rf test-results .pytest_cache
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} down -v
    {{container-tool}} rmi {{e2e-container-name}}:{{e2e-image-tag}} || true

# Full workflow: start container (builds if needed) and run tests
# Usage: just e2e-all <project-dir> [test-filter] [options] [no-cache]
e2e-all project_dir test_filter="" options="" no_cache="false" template=default-template:
    @echo "Starting E2E container (will build image if needed)..."
    @just e2e-up {{no_cache}}
    @echo ""
    @just test-e2e {{project_dir}} {{test_filter}} {{options}} {{template}}

# --- Per-template convenience wrappers ---

# Run E2E tests for the base template (tf-aws-ec2-base)
# Example: just test-e2e-base sandbox3 test_configuration                   # config only (no ci-dir needed)
# Example: just test-e2e-base sandbox3 "" ci-dir=sandbox-ci                 # all non-mutating tests
# Example: just test-e2e-base sandbox3 "" mutate=true,ci-dir=sandbox-ci     # include mutating tests
# Example: just test-e2e-base sandbox3 test_users ci-dir=sandbox-ci         # run a specific test
test-e2e-base project_dir="sandbox-e2e" test_filter="" options="":
    @just test-e2e {{project_dir}} "{{test_filter}}" "{{options}}" tf-aws-ec2-base

# Run E2E tests for the JupyterLab template (tf-aws-ec2-jupyterlab)
# Needs AWS credentials but NO test env vars and NO ci-dir (the local client proxy injects
# the identity token itself — there is no browser sign-in).
# Example: just test-e2e-jupyterlab sandbox-lab test_project_is_configurable   # config only
# Example: just test-e2e-jupyterlab sandbox-lab test_configuration              # all config tests
# Example: just test-e2e-jupyterlab sandbox-lab test_application                 # proxy + notebook in browser
test-e2e-jupyterlab project_dir="sandbox-e2e" test_filter="" options="":
    @just test-e2e {{project_dir}} "{{test_filter}}" "{{options}}" tf-aws-ec2-jupyterlab

# Run E2E tests for the EKS OIDC template (tf-aws-eks-oidc)
# Example: just test-e2e-eks-oidc sandbox-eks test_configuration                              # config only (no ci-dir needed)
# Example: just test-e2e-eks-oidc sandbox-eks "" ci-dir=sandbox-ci                            # all non-full-deploy, non-mutating tests
# Example: just test-e2e-eks-oidc sandbox-eks "" full-deploy=true,ci-dir=sandbox-ci           # include full-deploy tests
# Example: just test-e2e-eks-oidc sandbox-eks test_workspace ci-dir=sandbox-ci                # run a specific test
test-e2e-eks-oidc project_dir="sandbox-e2e" test_filter="" options="":
    @just test-e2e {{project_dir}} "{{test_filter}}" "{{options}}" tf-aws-eks-oidc

# Run E2E tests for the CI template (tf-aws-iam-ci)
test-e2e-ci project_dir="sandbox-e2e-ci" test_filter="" options="":
    @just test-e2e {{project_dir}} "{{test_filter}}" "{{options}}" tf-aws-iam-ci

# --- CI infrastructure commands ---

# Ensure the host is running (start if stopped)
# Usage: just ensure-host-running <project-dir>
ensure-host-running project_dir:
    #!/usr/bin/env bash
    set -euo pipefail
    STATUS=$(uv run jd host status -p {{project_dir}} 2>&1 || true)
    echo "$STATUS"
    if echo "$STATUS" | grep -q "running"; then
        echo "Host is already running."
    else
        echo "Host is not running, starting..."
        uv run jd host start -p {{project_dir}}
    fi

# Ensure the host is stopped (stop if running)
# Usage: just ensure-host-stopped <project-dir>
ensure-host-stopped project_dir:
    #!/usr/bin/env bash
    set -euo pipefail
    STATUS=$(uv run jd host status -p {{project_dir}} 2>&1 || true)
    echo "$STATUS"
    if echo "$STATUS" | grep -q "running"; then
        uv run jd host stop -p {{project_dir}}
    else
        echo "Host is not running, skipping stop."
    fi

# Initialize a new CI infrastructure project
# Usage: just init-ci [ci-dir]
# Example: just init-ci sandbox-ci
init-ci ci_dir="sandbox-ci":
    mkdir -p {{ci_dir}}
    uv run jd init {{ci_dir}} --engine terraform --provider aws --infrastructure iam --template ci

# Deploy a new base template project from scratch using CI infrastructure
# Usage: just ci-deploy-base <oauth-app-num> [ci-dir] [project-dir]
# Example: just ci-deploy-base 3
# Example: just ci-deploy-base 3 sandbox-ci sandbox-base
ci-deploy-base oauth_app_num ci_dir="sandbox-ci" project_dir="sandbox-base":
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -d "{{project_dir}}" ] && [ "$(ls -A {{project_dir}})" ]; then
        echo "Error: {{project_dir}} already exists and is not empty."
        echo "Remove it first to avoid overwriting an existing deployment."
        exit 1
    fi
    mkdir -p {{project_dir}}
    uv run jd init {{project_dir}} --engine terraform --provider aws --infrastructure ec2 --template base
    uv run python scripts/config_base_from_ci.py {{project_dir}} {{ci_dir}} {{oauth_app_num}}
    uv run jd up -y -p {{project_dir}}

# Discover and restore CI project from S3 store
ci-restore ci_dir="sandbox-ci":
    uv run python scripts/ci_restore.py {{ci_dir}}

# Find and restore a base template project from S3 by OAuth app subdomain
# Usage: just ci-restore-base <oauth-app-num> [ci-dir] [project-dir]
ci-restore-base oauth_app_num ci_dir="sandbox-ci" project_dir="sandbox-base":
    uv run python scripts/ci_restore_base.py {{ci_dir}} {{oauth_app_num}} {{project_dir}}

# Find and restore an EKS OIDC template project from S3 by OAuth app subdomain
# Usage: just ci-restore-eks <oauth-app-num> [ci-dir] [project-dir]
ci-restore-eks oauth_app_num ci_dir="sandbox-ci" project_dir="sandbox-e2e":
    uv run python scripts/ci_restore_eks.py {{ci_dir}} {{oauth_app_num}} {{project_dir}}

# Restore a jupyterlab template project from the S3 store (for tests/teardown/inspection).
# jupyterlab has no OAuth app / subdomain to look up (base/eks restore by subdomain), so
# pass a deployment_id to pick a specific project when several coexist (parallel runs);
# with none, restore the sole project. No --restore-secrets: the template has no masked
# secrets (AWS-identity auth).
# Usage: just ci-restore-jupyterlab [project-dir] [deployment-id]
ci-restore-jupyterlab project_dir="sandbox-e2e" deployment_id="":
    #!/usr/bin/env bash
    set -euo pipefail
    ARGS="{{project_dir}}"
    if [ -n "{{deployment_id}}" ]; then ARGS="$ARGS --deployment-id {{deployment_id}}"; fi
    uv run python {{justfile_directory()}}/scripts/ci_restore_jupyterlab.py $ARGS

# Tear down + delete jupyterlab e2e project(s) from the store. With a deployment_id, reap
# only that one (the standard e2e flow's own-deployment teardown). Without one, reap ALL —
# the nuclear option for a standalone cleanup of orphans from interrupted runs.
# Usage: just find-takedown-jupyterlab [project-dir] [deployment-id]
find-takedown-jupyterlab project_dir="sandbox-e2e" deployment_id="":
    #!/usr/bin/env bash
    set -euo pipefail
    ARGS="{{project_dir}}"
    if [ -n "{{deployment_id}}" ]; then ARGS="$ARGS --deployment-id {{deployment_id}}"; fi
    uv run python {{justfile_directory()}}/scripts/find_takedown_jupyterlab.py $ARGS

# Destroy jupyterlab E2E deployments older than N hours (the safety net for keep-on-failure).
# Scoped by the caller's credentials + the Template tag + age, so it cannot touch a dev deployment
# in another account, a base/eks deployment, or a run still in flight (E2E caps at 2h).
# Usage: just reap-stale-jupyterlab [older-than-hours] [project-dir] [extra-args]
# Example: just reap-stale-jupyterlab 12 sandbox-e2e --dry-run
reap-stale-jupyterlab older_than_hours="12" project_dir="sandbox-e2e" *extra_args="":
    uv run python scripts/reap_stale_jupyterlab.py \
        --older-than-hours {{older_than_hours}} --project-dir {{project_dir}} {{extra_args}}

# Find a base template project by subdomain, take it down (jd down), and delete from S3 store
# Exits successfully if no matching project is found (nothing to take down)
# Usage: just find-takedown-base <oauth-app-num> [ci-dir] [project-dir]
find-takedown-base oauth_app_num ci_dir="sandbox-ci" project_dir="sandbox-e2e":
    uv run python scripts/find_takedown_base.py {{ci_dir}} {{oauth_app_num}} {{project_dir}}

# Find an EKS OIDC template project by subdomain, take it down (jd down), and delete from S3 store
# Exits successfully if no matching project is found (nothing to take down)
# Usage: just find-takedown-eks <oauth-app-num> [ci-dir] [project-dir]
find-takedown-eks oauth_app_num ci_dir="sandbox-ci" project_dir="sandbox-e2e":
    uv run python scripts/find_takedown_eks.py {{ci_dir}} {{oauth_app_num}} {{project_dir}}

# Export local auth state to Secrets Manager
auth-export ci_dir="sandbox-ci":
    uv run python scripts/sync_auth_state.py export {{ci_dir}}

# Import auth state from Secrets Manager (run ci-restore first)
auth-import ci_dir="sandbox-ci":
    uv run python scripts/sync_auth_state.py import {{ci_dir}}

# Check local auth state cookie expiry (no AWS access needed)
auth-check:
    uv run python scripts/sync_auth_state.py check

# Print the GitHub bot account password from CI secrets
auth-bot-password ci_dir="sandbox-ci":
    @uv run python scripts/auth_bot_secret.py {{ci_dir}} password

# Generate a 2FA code for the GitHub bot account (requires oathtool)
auth-bot-2fa ci_dir="sandbox-ci":
    @uv run python scripts/auth_bot_secret.py {{ci_dir}} totp

# Print the GitHub bot account email from CI project variables
auth-bot-email ci_dir="sandbox-ci":
    @uv run jd show -v github_bot_account_email --text --path {{ci_dir}}

# Print the GitHub bot account username
auth-bot-username ci_dir="sandbox-ci":
    @uv run jd show -v github_bot_account_username --text --path {{ci_dir}}

# Get the ECR repository URL for a given OAuth app number
ci-e2e-base-ecr-url oauth_app_num ci_dir="sandbox-ci":
    @uv run jd show -o ecr_repository_url_{{oauth_app_num}} --text -p {{ci_dir}}

# Get the test results S3 bucket name
ci-test-results-bucket ci_dir="sandbox-ci":
    @uv run jd show -o test_results_bucket_name --text -p {{ci_dir}}

# Upload test results to S3
# The first argument is only a path segment under the timestamp prefix: the OAuth app number for
# the templates that have one, the ECR slot for the jupyterlab template, which does not.
# Usage: just ci-upload-test-results <path-segment> [ci-dir] [results-dir]
ci-upload-test-results path_segment ci_dir="sandbox-ci" results_dir="test-results":
    #!/usr/bin/env bash
    set -euo pipefail

    if [ ! -d "{{results_dir}}" ] || [ -z "$(ls -A {{results_dir}} 2>/dev/null)" ]; then
        echo "No test results to upload ({{results_dir}} is empty or missing)"
        exit 0
    fi

    TIMESTAMP=$(date -u +"%Y-%m-%d-%H-%M")
    BUCKET=$(just ci-test-results-bucket {{ci_dir}})
    S3_PATH="s3://${BUCKET}/${TIMESTAMP}/{{path_segment}}/"

    echo "Uploading test results to ${S3_PATH}..."
    aws s3 cp "{{results_dir}}/" "$S3_PATH" --recursive
    echo "✓ Uploaded to ${S3_PATH}"

# Build the CI E2E image (base + workspace code + deps + playwright baked in)
# This replaces `just e2e-up` + `just e2e-sync` with a single self-contained image.
# Usage: just ci-e2e-base-build                          # local: no cache
# Usage: just ci-e2e-base-build <ecr-url>:latest         # CI: use ECR :latest as layer cache
# Usage: just ci-e2e-base-build "" "--build-arg INSTALL_MODE=release --build-arg PKG_VERSION=..."
ci-e2e-base-build cache_from="" extra_args="":
    #!/usr/bin/env bash
    set -euo pipefail

    BASE_DOCKERFILE=$(uv run python -c \
        "from pytest_jupyter_deploy.image import IMAGE_PATH; print(IMAGE_PATH / 'Dockerfile')")
    BASE_DIR=$(dirname "$BASE_DOCKERFILE")

    echo "Building base E2E image..."
    {{container-tool}} build \
        -f "$BASE_DOCKERFILE" \
        --build-arg USER_UID={{HOST_UID}} \
        --build-arg USER_GID={{HOST_GID}} \
        -t jupyter-deploy-e2e:base \
        "$BASE_DIR"

    echo "Building CI E2E image..."
    CACHE_ARG=""
    if [ -n "{{cache_from}}" ]; then
        CACHE_ARG="--cache-from={{cache_from}}"
        echo "Using cache from: {{cache_from}}"
    fi

    {{container-tool}} build \
        -f .github/e2e-shared/Dockerfile \
        --build-arg BASE_IMAGE=jupyter-deploy-e2e:base \
        $CACHE_ARG \
        {{extra_args}} \
        -t jupyter-deploy-e2e-base:latest \
        .

    echo "✓ CI E2E image built: jupyter-deploy-e2e-base:latest"

# Push the CI E2E image to ECR
# Usage: just ci-e2e-base-push <oauth-app-num> [extra-tag]
# Pushes as :latest, and also as :<extra-tag> if provided (e.g. git sha)
ci-e2e-base-push oauth_app_num extra_tag="" ci_dir="sandbox-ci":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_URL=$(just ci-e2e-base-ecr-url {{oauth_app_num}} {{ci_dir}})
    ECR_REGISTRY=$(echo "$ECR_URL" | cut -d'/' -f1)
    REGION=$(uv run jd show -o region --text -p {{ci_dir}})

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pushing to $ECR_URL..."
    {{container-tool}} tag jupyter-deploy-e2e-base:latest "$ECR_URL:latest"
    # Retried: one transient ECR network error otherwise fails the whole E2E run (#511, #505).
    for i in 1 2 3; do
        {{container-tool}} push "$ECR_URL:latest" && break
        [ "$i" = 3 ] && exit 1
        echo "Push failed (attempt $i/3), retrying in 30s..."
        sleep 30
    done

    if [ -n "{{extra_tag}}" ]; then
        {{container-tool}} tag jupyter-deploy-e2e-base:latest "$ECR_URL:{{extra_tag}}"
        # Retried: one transient ECR network error otherwise fails the whole E2E run (#511, #505).
        for i in 1 2 3; do
            {{container-tool}} push "$ECR_URL:{{extra_tag}}" && break
            [ "$i" = 3 ] && exit 1
            echo "Push failed (attempt $i/3), retrying in 30s..."
            sleep 30
        done
        echo "✓ Pushed $ECR_URL:latest and $ECR_URL:{{extra_tag}}"
    else
        echo "✓ Pushed $ECR_URL:latest"
    fi

# Pull a CI E2E image from ECR and tag as jupyter-deploy-e2e-base:latest
# Usage: just ci-e2e-base-pull <oauth-app-num> [tag]
ci-e2e-base-pull oauth_app_num tag="latest" ci_dir="sandbox-ci":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_URL=$(just ci-e2e-base-ecr-url {{oauth_app_num}} {{ci_dir}})
    ECR_REGISTRY=$(echo "$ECR_URL" | cut -d'/' -f1)
    REGION=$(uv run jd show -o region --text -p {{ci_dir}})

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pulling $ECR_URL:{{tag}}..."
    # Retried: one transient ECR network error otherwise fails the whole E2E run (#511, #505).
    for i in 1 2 3; do
        {{container-tool}} pull "$ECR_URL:{{tag}}" && break
        [ "$i" = 3 ] && exit 1
        echo "Pull failed (attempt $i/3), retrying in 30s..."
        sleep 30
    done
    {{container-tool}} tag "$ECR_URL:{{tag}}" jupyter-deploy-e2e-base:latest
    echo "✓ Pulled and tagged as jupyter-deploy-e2e-base:latest"

# Pull a CI E2E image from ECR for EKS tests and tag as jupyter-deploy-e2e-base:latest
# Usage: just ci-e2e-eks-pull <oauth-app-num> [tag]
ci-e2e-eks-pull oauth_app_num tag="latest" ci_dir="sandbox-ci":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_URL=$(just ci-e2e-base-ecr-url {{oauth_app_num}} {{ci_dir}})
    ECR_REGISTRY=$(echo "$ECR_URL" | cut -d'/' -f1)
    REGION=$(uv run jd show -o region --text -p {{ci_dir}})

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pulling $ECR_URL:{{tag}}..."
    # Retried: one transient ECR network error otherwise fails the whole E2E run (#511, #505).
    for i in 1 2 3; do
        {{container-tool}} pull "$ECR_URL:{{tag}}" && break
        [ "$i" = 3 ] && exit 1
        echo "Pull failed (attempt $i/3), retrying in 30s..."
        sleep 30
    done
    {{container-tool}} tag "$ECR_URL:{{tag}}" jupyter-deploy-e2e-base:latest
    echo "✓ Pulled and tagged as jupyter-deploy-e2e-base:latest"

# Deploy an EKS OIDC project from scratch INSIDE the pre-built E2E container.
# Unlike the base template (which wraps deploy in the test_deployment pytest), this
# runs jd init/config/up as explicit, log-streaming steps so the ~30-min EKS deploy
# is readable in its own CI job. Deploying in-container means a pypi-mode image
# deploys the PUBLISHED package, not the runner's workspace code. The verify test
# runs separately afterwards via `just test-e2e-eks-oidc <dir> test_deployment full-deploy=true`.
#
# Prerequisite: `.env` already generated on the host (just env-setup-eks "" ...).
# Usage: just ci-e2e-eks-deploy <project-dir> [ci-dir]
ci-e2e-eks-deploy project_dir="sandbox-e2e" ci_dir="sandbox-ci":
    #!/usr/bin/env bash
    set -euo pipefail

    EKS_CONFIG="libs/jupyter-deploy-tf-aws-eks-oidc/tests/e2e/configurations/base.yaml"
    if [ ! -f "$EKS_CONFIG" ]; then
        echo "Error: EKS config not found at $EKS_CONFIG"
        exit 1
    fi
    if [ ! -d "{{ci_dir}}" ]; then
        echo "Error: CI directory '{{ci_dir}}' does not exist"
        exit 1
    fi

    # AWS_REGION must be set: the compose file interpolates ${AWS_REGION} from the
    # shell env to inject it into the container, and the SDK treats "" as broken.
    # In CI it is exported by configure-aws-credentials; fall back to local AWS
    # config for dev runs. (AWS creds flow the same way via compose interpolation.)
    : "${AWS_REGION:=$(aws configure get region 2>/dev/null || true)}"
    if [ -z "${AWS_REGION:-}" ]; then
        echo "Error: AWS_REGION is not set and no default region in AWS config"
        exit 1
    fi
    export AWS_REGION

    # Start the pre-built container with the project dir + CI dir mounted.
    mkdir -p "{{justfile_directory()}}/{{project_dir}}"
    OVERRIDE_FILE="{{justfile_directory()}}/docker-compose.e2e-override.yml"
    {
        echo "services:"
        echo "  e2e:"
        echo "    image: jupyter-deploy-e2e-base:latest"
        echo "    volumes:"
        echo "      - ./{{project_dir}}:/workspace/{{project_dir}}"
        echo "      - ./{{ci_dir}}:/workspace/{{ci_dir}}"
    } > "$OVERRIDE_FILE"
    trap 'rm -f "$OVERRIDE_FILE"' EXIT

    echo "Starting E2E container (pre-built image)..."
    mkdir -p ~/.kube  # must exist before compose up; Docker creates missing bind-mount sources as root
    mkdir -p ~/.terraform.d/plugin-cache  # same: bind-mounted at the identical path in the container
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} down
    {{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} -f "$OVERRIDE_FILE" up -d --no-build

    # Deploy via explicit jd steps inside the container. Activate the venv directly
    # (not `uv run`, which would re-sync the workspace and clobber a pypi install).
    EXEC="{{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} exec -e PYTHONUNBUFFERED=1 e2e bash -c"

    # init first (writes template files into the empty project dir), then drop in
    # the rendered variables.yaml, then config + up.
    echo "=== jd init ==="
    $EXEC ". .venv/bin/activate && cd /workspace && jupyter-deploy init -E terraform -P aws -I eks -T oidc {{project_dir}}"

    echo "=== render variables.yaml from $EKS_CONFIG ==="
    set -a
    source {{justfile_directory()}}/.env
    set +a
    envsubst < "$EKS_CONFIG" > "{{project_dir}}/variables.yaml"

    echo "=== jd config ==="
    $EXEC ". .venv/bin/activate && cd /workspace/{{project_dir}} && jupyter-deploy config -v"
    echo "=== jd up ==="
    $EXEC ". .venv/bin/activate && cd /workspace/{{project_dir}} && jupyter-deploy up -y -v"
    echo "✓ EKS deployment complete"

# Deploy an aws-ec2-jupyterlab project from scratch INSIDE the pre-built E2E container.
# Mirrors ci-e2e-eks-deploy but far simpler: the jupyterlab template has NO required
# variables and NO browser sign-in (access is gated by the caller's AWS identity), so
# there is no .env / variables.yaml to render — an empty configuration is complete.
# Deploying in-container means a pypi-mode image deploys the PUBLISHED package, not the
# runner's workspace code. Tests run separately afterwards via `just test-e2e-jupyterlab`.
#
# `options` are appended to the deploy's test-e2e options, e.g. image=jupyter-deploy-e2e-cli to
# deploy with the CLI release image instead of the template E2E image.
#
# Usage: just ci-e2e-jupyterlab-deploy <project-dir> [options]
# Example: just ci-e2e-jupyterlab-deploy sandbox-e2e image=jupyter-deploy-e2e-cli
ci-e2e-jupyterlab-deploy project_dir="sandbox-e2e" options="":
    #!/usr/bin/env bash
    set -euo pipefail

    # AWS_REGION must be set: the compose file interpolates ${AWS_REGION} from the
    # shell env to inject it into the container, and the SDK treats "" as broken.
    # In CI it is exported by configure-aws-credentials; fall back to local AWS
    # config for dev runs. (AWS creds flow the same way via compose interpolation.)
    : "${AWS_REGION:=$(aws configure get region 2>/dev/null || true)}"
    if [ -z "${AWS_REGION:-}" ]; then
        echo "Error: AWS_REGION is not set and no default region in AWS config"
        exit 1
    fi
    export AWS_REGION

    # `test-e2e` below writes the compose override (same path, same image, plus the test-results
    # mount) and restarts the container itself, so this recipe only has to guarantee the project
    # dir exists for it to mount.
    mkdir -p "{{justfile_directory()}}/{{project_dir}}"

    # Deploy THROUGH pytest, in fresh-deploy mode: the project dir is empty, so `test-e2e`
    # omits --e2e-existing-project and the session-scoped e2e_deployment fixture runs
    # `jd init` / `config` / `up -y` INSIDE the pytest session. That is what makes
    # test_immediately_available_after_deployment mean anything — the assertion runs in the
    # same process, seconds after the apply returns, with no `jd config` and no container
    # restart in between (which is what a separate verify step used to insert, masking exactly
    # the propagation delay a user would feel). It also removes the need to force-pass
    # --with-full-deployment, which was the smell that flagged the old arrangement.
    #
    # Capture the rc but do NOT abort: the deployment_id must still be emitted below so a
    # mid-apply failure can be torn down scoped to its own deployment (`jd up` backs the
    # partial state up to the store even on failure).
    echo "=== deploy + verify (pytest fresh-deploy) ==="
    DEPLOY_RC=0
    DEPLOY_OPTS="skip-sync=true"
    if [ -n "{{options}}" ]; then DEPLOY_OPTS="$DEPLOY_OPTS,{{options}}"; fi
    just test-e2e-jupyterlab {{project_dir}} "test_deployment" "$DEPLOY_OPTS" || DEPLOY_RC=$?

    # Emit the deployment_id so the caller can scope teardown to THIS deployment (parallel
    # runs each reap only their own). Written to $GITHUB_OUTPUT in CI.
    EXEC="{{container-tool}} compose --project-directory {{justfile_directory()}} -f {{e2e-compose-file}} exec -e PYTHONUNBUFFERED=1 e2e bash -c"
    echo "=== deployment id ==="
    DEPLOYMENT_ID=$($EXEC ". .venv/bin/activate && cd /workspace/{{project_dir}} && jupyter-deploy show -o deployment_id --text" 2>/dev/null | tr -d '[:space:]' || true)
    echo "deployment_id=$DEPLOYMENT_ID"
    if [ -n "${GITHUB_OUTPUT:-}" ]; then echo "deployment_id=$DEPLOYMENT_ID" >> "$GITHUB_OUTPUT"; fi
    exit "$DEPLOY_RC"

# --- CLI release E2E commands ---

# Build the CLI release E2E image
# Reuses the same base image as ci-e2e-base-build, but layers .github/e2e-cli/Dockerfile.
# Usage: just ci-e2e-cli-build                           # local: no cache, workspace mode
# Usage: just ci-e2e-cli-build <ecr-url>:jd-aws          # CI: use ECR tag as layer cache
# Usage: just ci-e2e-cli-build "" "--build-arg INSTALL_MODE=pypi --build-arg INSTALL_VARIANT=bare --build-arg PKG_VERSION=..."
ci-e2e-cli-build cache_from="" extra_args="":
    #!/usr/bin/env bash
    set -euo pipefail

    BASE_DOCKERFILE=$(uv run python -c \
        "from pytest_jupyter_deploy.image import IMAGE_PATH; print(IMAGE_PATH / 'Dockerfile')")
    BASE_DIR=$(dirname "$BASE_DOCKERFILE")

    echo "Building base E2E image..."
    {{container-tool}} build \
        -f "$BASE_DOCKERFILE" \
        --build-arg USER_UID={{HOST_UID}} \
        --build-arg USER_GID={{HOST_GID}} \
        -t jupyter-deploy-e2e:base \
        "$BASE_DIR"

    echo "Building CLI E2E image..."
    CACHE_ARG=""
    if [ -n "{{cache_from}}" ]; then
        CACHE_ARG="--cache-from={{cache_from}}"
        echo "Using cache from: {{cache_from}}"
    fi

    {{container-tool}} build \
        -f .github/e2e-cli/Dockerfile \
        --build-arg BASE_IMAGE=jupyter-deploy-e2e:base \
        $CACHE_ARG \
        {{extra_args}} \
        -t jupyter-deploy-e2e-cli:latest \
        .

    echo "✓ CLI E2E image built: jupyter-deploy-e2e-cli:latest"

# Push the CLI E2E image to ECR (reuses e2e-image-2 repo with jd-bare/jd-aws tags)
# Usage: just ci-e2e-cli-push <variant> [ci-dir]
# Example: just ci-e2e-cli-push bare
# Example: just ci-e2e-cli-push aws
ci-e2e-cli-push variant ci_dir="sandbox-ci":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_URL=$(just ci-e2e-base-ecr-url 2 {{ci_dir}})
    ECR_REGISTRY=$(echo "$ECR_URL" | cut -d'/' -f1)
    REGION=$(uv run jd show -o region --text -p {{ci_dir}})
    TAG="jd-{{variant}}"

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pushing to $ECR_URL:$TAG..."
    {{container-tool}} tag jupyter-deploy-e2e-cli:latest "$ECR_URL:$TAG"
    # Retried: one transient ECR network error otherwise fails the whole E2E run (#511, #505).
    for i in 1 2 3; do
        {{container-tool}} push "$ECR_URL:$TAG" && break
        [ "$i" = 3 ] && exit 1
        echo "Push failed (attempt $i/3), retrying in 30s..."
        sleep 30
    done
    echo "✓ Pushed $ECR_URL:$TAG"

# Pull a CLI E2E image from ECR and tag as jupyter-deploy-e2e-cli:latest
# Usage: just ci-e2e-cli-pull <variant> [ci-dir]
# Example: just ci-e2e-cli-pull bare
# Example: just ci-e2e-cli-pull aws
ci-e2e-cli-pull variant ci_dir="sandbox-ci":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_URL=$(just ci-e2e-base-ecr-url 2 {{ci_dir}})
    ECR_REGISTRY=$(echo "$ECR_URL" | cut -d'/' -f1)
    REGION=$(uv run jd show -o region --text -p {{ci_dir}})
    TAG="jd-{{variant}}"

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pulling $ECR_URL:$TAG..."
    # Retried: one transient ECR network error otherwise fails the whole E2E run (#511, #505).
    for i in 1 2 3; do
        {{container-tool}} pull "$ECR_URL:$TAG" && break
        [ "$i" = 3 ] && exit 1
        echo "Pull failed (attempt $i/3), retrying in 30s..."
        sleep 30
    done
    {{container-tool}} tag "$ECR_URL:$TAG" jupyter-deploy-e2e-cli:latest
    echo "✓ Pulled and tagged as jupyter-deploy-e2e-cli:latest"

# Run CLI smoke tests in a pre-built CLI E2E image
# For the bare track, the default workspace image has all deps (including boto3),
# so the bare installation tests would fail. When no custom image is provided,
# this recipe auto-builds a pypi bare image from the published PyPI version.
# Variants: bare (CLI only), aws (CLI[aws]), aws-k8s (CLI[aws,k8s] + k8s tests),
# aws-proxy (CLI[aws,proxy] — proxy from prod PyPI + proxy install tests).
# Usage: just test-smoke-cli bare                              # auto-builds pypi bare image
# Usage: just test-smoke-cli aws                               # uses default workspace image
# Usage: just test-smoke-cli aws-k8s                           # aws + k8s installation tests
# Usage: just test-smoke-cli aws-proxy                         # aws + proxy installation tests
# Usage: just test-smoke-cli bare my-image:tag                 # custom image (skip build)
test-smoke-cli variant image="" log_level="INFO":
    #!/usr/bin/env bash
    set -euo pipefail

    if [ "{{variant}}" = "bare" ]; then
        FILTER='-k "not aws_installation and not k8s_installation and not proxy_installation"'
    elif [ "{{variant}}" = "aws" ]; then
        FILTER='-k "not bare_installation and not k8s_installation and not proxy_installation"'
    elif [ "{{variant}}" = "aws-k8s" ]; then
        FILTER='-k "not bare_installation and not proxy_installation"'
    elif [ "{{variant}}" = "aws-proxy" ]; then
        # aws + proxy install tests (boto3 present via [aws]; proxy console script via [proxy]).
        FILTER='-k "not bare_installation and not k8s_installation"'
    else
        echo "Error: variant must be 'bare', 'aws', 'aws-k8s' or 'aws-proxy', got '{{variant}}'"
        exit 1
    fi

    # Resolve image: use provided image, or auto-build a pypi variant image
    IMAGE="{{image}}"
    if [ -z "$IMAGE" ]; then
        VERSION=$(cd libs/jupyter-deploy && uv version --short)
        echo "Building pypi {{variant}} image (jupyter-deploy==$VERSION from PyPI)..."
        just ci-e2e-cli-build "" \
            "--build-arg INSTALL_MODE=pypi --build-arg INSTALL_VARIANT={{variant}} --build-arg PKG_VERSION=$VERSION --build-arg EXTRA_INDEX_URL=https://pypi.org/simple/"
        IMAGE="jupyter-deploy-e2e-cli:latest"
    fi

    echo "Running CLI smoke tests ({{variant}} track, image=$IMAGE)..."
    {{container-tool}} run --rm \
        -e PYTHONUNBUFFERED=1 \
        "$IMAGE" \
        bash -c ". .venv/bin/activate && \
            pytest libs/jupyter-deploy/tests/e2e/ \
                $FILTER --no-cov -v --log-cli-level={{log_level}}"

# Run CLI functional tests (cli marker) against an existing deployment
# Uses the pre-built CLI E2E image via test-e2e with skip-sync
# Usage: just test-e2e-cli <project-dir> [test-filter] [options]
# Example: just test-e2e-cli sandbox-e2e                     # run all cli tests
# Example: just test-e2e-cli sandbox-e2e test_show            # run specific tests
# Example: just test-e2e-cli sandbox-e2e "" log-level=debug   # with debug logging
# Example: just test-e2e-cli sandbox-e2e "" ci-dir=sandbox-ci # CI mode
test-e2e-cli project_dir test_filter="" options="":
    #!/usr/bin/env bash
    set -euo pipefail
    # Prepend CLI-specific options, then append any user-supplied options
    CLI_OPTS="skip-sync=true,marker=cli,image=jupyter-deploy-e2e-cli"
    if [ -n "{{options}}" ]; then
        CLI_OPTS="$CLI_OPTS,{{options}}"
    fi
    just test-e2e "{{project_dir}}" "{{test_filter}}" "$CLI_OPTS" tf-aws-ec2-base

# Run jupyterlab CLI functional tests (proxy marker) against an existing deployment.
# Mirrors test-e2e-cli, but selects `proxy` instead of `cli`: the generic CLI paths are already
# gated by the base/eks cli sets, so this template contributes only the code it alone reaches
# (`jd proxy`, `jd open` in proxy mode, the connect-info AWS calls).
# Usage: just test-e2e-cli-jupyterlab <project-dir> [test-filter] [options]
test-e2e-cli-jupyterlab project_dir test_filter="" options="":
    #!/usr/bin/env bash
    set -euo pipefail
    # marker= goes LAST: test-e2e reads it with `marker=[^,]+`, so a trailing comma would truncate it
    CLI_OPTS="skip-sync=true,image=jupyter-deploy-e2e-cli"
    if [ -n "{{options}}" ]; then
        CLI_OPTS="$CLI_OPTS,{{options}}"
    fi
    just test-e2e "{{project_dir}}" "{{test_filter}}" "$CLI_OPTS,marker=proxy or cli" tf-aws-ec2-jupyterlab

# Run EKS OIDC CLI functional tests (cli marker) against an existing deployment
# Mirrors test-e2e-cli but targets the tf-aws-eks-oidc template.
test-e2e-cli-eks project_dir test_filter="" options="":
    #!/usr/bin/env bash
    set -euo pipefail
    # Prepend CLI-specific options, then append any user-supplied options
    CLI_OPTS="skip-sync=true,marker=cli,image=jupyter-deploy-e2e-cli"
    if [ -n "{{options}}" ]; then
        CLI_OPTS="$CLI_OPTS,{{options}}"
    fi
    just test-e2e "{{project_dir}}" "{{test_filter}}" "$CLI_OPTS" tf-aws-eks-oidc

# Generate .env for base template E2E tests
# Two modes:
#   Existing project: reads deployment variables from the project via `jd show -v`
#   Fresh deploy:     pass "" as project-dir, provide deployment vars as options
# Usage: just env-setup-base <project-dir> [ci-dir] [oauth-app-num] [options]
# Options: comma-separated key=value pairs (same format as test-e2e options)
# Quote options containing [] values (zsh treats brackets as glob patterns)
# Example: just env-setup-base sandbox-e2e sandbox-ci 4 user=botuser,safe-user=realuser
# Example: just env-setup-base "" sandbox-ci 4 'user=botuser,safe-user=realuser'
# Note: availability-zone is read from the project; alt-availability-zone must be supplied, and must
# be a zone the default VPC has a subnet in (the template selects its subnet by zone).
# Example: just env-setup-base sandbox-e2e sandbox-ci 1 alt-availability-zone=us-west-2b
env-setup-base project_dir ci_dir="sandbox-ci" oauth_app_num="1" options="":
    uv run python scripts/env_setup_base.py "{{project_dir}}" {{ci_dir}} {{oauth_app_num}} "{{options}}"

# Generate .env for EKS OIDC template E2E tests
# Two modes:
#   Existing project: reads deployment variables from the project via `jd show -v`
#   Fresh deploy:     pass "" as project-dir, provide deployment vars as options
# Usage: just env-setup-eks <project-dir> [ci-dir] [oauth-app-num] [options]
# Options: comma-separated key=value pairs (same format as test-e2e options)
# Example: just env-setup-eks sandbox-e2e sandbox-ci 4 org=jupyter-infra,team=my-team,rbac-team=my-team
# Example: just env-setup-eks "" sandbox-ci 4 'org=jupyter-infra,team=my-team,rbac-team=my-team'
env-setup-eks project_dir ci_dir="sandbox-ci" oauth_app_num="4" options="":
    uv run python scripts/env_setup_eks.py "{{project_dir}}" {{ci_dir}} {{oauth_app_num}} "{{options}}"

# Generate a .env for jupyterlab template E2E tests.
# The jupyterlab template needs NO identity test vars (no OAuth/domain/user/team/org) and NO
# CI-project lookup — access is authorized by the caller's own AWS identity, and the auth tests
# revoke/restore that same principal, so there is nothing to fetch from sandbox-ci. Seeds the
# container build vars (which `test-e2e` then auto-populates: HOST_UID/GID/E2E_DOCKERFILE/
# AWS_REGION) plus the mutating-pass instance types.
#
# Options: comma-separated key=value pairs, to override the env.example defaults.
#   alt-availability-zone=<zone>        zone the volume-preserving swap moves the deployment into
#   cpu-instance=<type>                 instance type apply #2 switches back to
#   gpu-instance=<type>                 instance type apply #1 switches to
#   larger-log-retention-days=<days>    retention value applied alongside the instance swap
#
# Usage: just env-setup-jupyterlab [options]
# Example: just env-setup-jupyterlab gpu-instance=g5.xlarge
env-setup-jupyterlab options="":
    #!/usr/bin/env bash
    set -euo pipefail

    cp libs/jupyter-deploy-tf-aws-ec2-jupyterlab/tests/e2e/configurations/env.example .env

    # Replace a KEY=value line in .env if the matching option was given.
    override() {
        local opt_key="$1" env_key="$2"
        if echo "{{options}}" | grep -qE "(^|,)${opt_key}="; then
            local value
            value=$(echo "{{options}}" | grep -oE "(^|,)${opt_key}=[^,]+" | cut -d'=' -f2)
            sed -i "s|^${env_key}=.*|${env_key}=${value}|" .env
            echo "  - ${env_key}=${value}"
        fi
    }

    override availability-zone JD_E2E_AVAILABILITY_ZONE
    override alt-availability-zone JD_E2E_ALT_AVAILABILITY_ZONE
    override cpu-instance JD_E2E_CPU_INSTANCE
    override gpu-instance JD_E2E_GPU_INSTANCE
    override larger-log-retention-days JD_E2E_LARGER_LOG_RETENTION_DAYS
    echo "✓ Seeded .env for the jupyterlab template"

# --- roborev review image (tf-aws-iam-review template) ---

# Build the roborev review image (self-contained: roborev + claude-code agent + gh)
# Usage: just ci-review-build                     # local: no cache
# Usage: just ci-review-build <ecr-url>:latest    # CI: use ECR :latest as layer cache
ci-review-build cache_from="":
    #!/usr/bin/env bash
    set -euo pipefail

    CACHE_ARG=""
    if [ -n "{{cache_from}}" ]; then
        CACHE_ARG="--cache-from={{cache_from}}"
        echo "Using cache from: {{cache_from}}"
    fi

    {{container-tool}} build \
        -f .github/review/Dockerfile \
        $CACHE_ARG \
        -t jupyter-deploy-review:latest \
        .

    echo "✓ Review image built: jupyter-deploy-review:latest"

# Push the roborev review image to ECR
# Usage: just ci-review-push <ecr-repo-url> [extra-tag]
# Pushes as :latest, and also as :<extra-tag> if provided (e.g. git sha)
ci-review-push ecr_url extra_tag="":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_REGISTRY=$(echo "{{ecr_url}}" | cut -d'/' -f1)
    REGION=$(echo "{{ecr_url}}" | cut -d'.' -f4)

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pushing to {{ecr_url}}..."
    {{container-tool}} tag jupyter-deploy-review:latest "{{ecr_url}}:latest"
    {{container-tool}} push "{{ecr_url}}:latest"

    if [ -n "{{extra_tag}}" ]; then
        {{container-tool}} tag jupyter-deploy-review:latest "{{ecr_url}}:{{extra_tag}}"
        {{container-tool}} push "{{ecr_url}}:{{extra_tag}}"
        echo "✓ Pushed {{ecr_url}}:latest and {{ecr_url}}:{{extra_tag}}"
    else
        echo "✓ Pushed {{ecr_url}}:latest"
    fi

# Pull the roborev review image from ECR and tag as jupyter-deploy-review:latest
# Usage: just ci-review-pull <ecr-repo-url> [tag]
ci-review-pull ecr_url tag="latest":
    #!/usr/bin/env bash
    set -euo pipefail

    ECR_REGISTRY=$(echo "{{ecr_url}}" | cut -d'/' -f1)
    REGION=$(echo "{{ecr_url}}" | cut -d'.' -f4)

    echo "Logging in to ECR..."
    aws ecr get-login-password --region "$REGION" \
        | {{container-tool}} login --username AWS --password-stdin "$ECR_REGISTRY"

    echo "Pulling {{ecr_url}}:{{tag}}..."
    {{container-tool}} pull "{{ecr_url}}:{{tag}}"
    {{container-tool}} tag "{{ecr_url}}:{{tag}}" jupyter-deploy-review:latest
    echo "✓ Pulled and tagged as jupyter-deploy-review:latest"

# --- roborev local review ---

# AI review of the current branch vs main (roborev, runs locally, no daemon)
review:
    #!/usr/bin/env bash
    set -euo pipefail
    command -v roborev >/dev/null 2>&1 || { echo "roborev not found. Install it from https://roborev.io, then optionally run 'just review-setup'."; exit 1; }
    roborev review --branch --local --wait

# Opt-in: install the roborev post-commit hook for continuous local review
review-setup:
    #!/usr/bin/env bash
    set -euo pipefail
    command -v roborev >/dev/null 2>&1 || { echo "roborev not found. Install it from https://roborev.io first."; exit 1; }
    roborev init --agent claude-code
