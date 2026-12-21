#!/bin/bash
set -e

exec > >(tee -a /var/log/jupyter-deploy/check-status.log) 2>&1

REQUIRED_CONTAINERS=("jupyter" "traefik" "oauth")
# docker-startup.sh records whether the compose file carries the credential sidecar.
grep -qs '^BEDROCK_ENABLED=true$' /opt/docker/.env && REQUIRED_CONTAINERS+=("bedrock-sidecar")
ACME_FILE="/opt/docker/acme.json"
# Hash of the acme.json last saved to the certs secret; sync-acme.sh seeds it on restore.
ACME_UPLOADED_HASH_FILE="/opt/docker/acme-uploaded.sha256"
STARTED_FLAG="/opt/docker/started.txt"

log_message() {
  local timestamp=$(date +"%Y-%m-%d %H:%M:%S")
  echo "[$timestamp] $*"
}

check_started_flag() {
  if [ ! -f "$STARTED_FLAG" ]; then
    return 1
  fi
  return 0
}

check_docker_running() {
  if ! docker info >/dev/null 2>&1; then
    log_message "Docker daemon is not running"
    return 1
  fi
  return 0
}

check_containers() {
  # Check if all containers exist
  for container in "${REQUIRED_CONTAINERS[@]}"; do
    container_status=$(docker ps --format json --filter "name=^${container}$" 2>/dev/null | jq -r '.Status // empty')

    if [ -z "$container_status" ]; then
      log_message "Stopped: container $container does not exist"
      return 2
    fi
    
    # Check if container is explicitly restarting
    if echo "$container_status" | grep -q "Restarting"; then
      log_message "Out-of-service: container $container is stuck in a restart loop"
      return 3
    fi

    # Check for excessive restarts
    if echo "$container_status" | grep -q "restarts)"; then
      restart_info=$(echo "$container_status" | grep -o '([0-9]* restarts)')
      restart_count=$(echo "$restart_info" | grep -o '[0-9]*')
      if [ "$restart_count" -gt 3 ]; then
        log_message "Out-of-service: container $container has restarted $restart_count times"
        return 3
      fi
    fi

    if echo "$container_status" | grep -q "(unhealthy)"; then
      log_message "Out-of-service: container $container is unhealthy"
      return 3
    fi

    # If the container has a health check but isn't healthy yet
    # mark as initializing until the health check passes.
    if echo "$container_status" | grep -q "(health" && ! echo "$container_status" | grep -q "(healthy)"; then
      log_message "Starting: container $container is in transition health state"
      return 1  # Return 1 for starting state
    fi
    # container is OK
  done

  return 0
}

check_certs() {
  if [ ! -f "$ACME_FILE" ]; then
    log_message "Initializing: ACME file does not exist: $ACME_FILE"
    return 1
  fi
  if [ ! -s "$ACME_FILE" ] || [ "$(stat -c%s "$ACME_FILE")" -lt 500 ]; then
    log_message "Initializing: ACME file exists but either empty or too small to contain certs"
    return 1
  fi
  # check certs file has at least one cert
  if jq -e '.letsencrypt.Certificates | length > 0' "$ACME_FILE" >/dev/null 2>&1; then
    return 0
  fi
  log_message "Initializing: ACME file does not have certificates yet"
  return 1
}

check_jupyter_ready() {
  # Same probe as the jupyter container's healthcheck: the kernel API, and a file from the
  # server's /static/ handler, which tornado 6.5.9 broke while /lab/favicon.ico kept answering.
  if docker exec jupyter curl -sf "http://localhost:8888/api/kernelspecs" >/dev/null 2>&1 \
    && docker exec jupyter curl -sf "http://localhost:8888/static/favicon.ico" >/dev/null 2>&1; then
    return 0
  else
    log_message "Containers running but Jupyter not ready yet"
    return 1
  fi
}

# Save the certificates to the secret whenever they differ from the last saved copy, so a
# replacement instance restores them instead of requesting new ones from Let's Encrypt.
# Keyed on content rather than on a state transition: Traefik commonly gets the certificate
# while docker-startup.sh still waits on the health checks, so the first status a fresh
# instance reports after INITIALIZING is already IN_SERVICE. Traefik also renews in place.
upload_certs_if_changed() {
  local current_hash
  current_hash=$(sha256sum "$ACME_FILE" | cut -d' ' -f1)
  if [ "$current_hash" = "$(cat "$ACME_UPLOADED_HASH_FILE" 2>/dev/null)" ]; then
    return 0
  fi
  log_message "Certificates differ from the last saved copy - uploading certificates"
  if /usr/local/bin/upload-acme.sh; then
    echo "$current_hash" > "$ACME_UPLOADED_HASH_FILE"
    log_message "Successfully uploaded certificates to secret"
  else
    log_message "Warning: Failed to upload certificates to secret"
  fi
}

# Main status check
main() {
  set +e

  if ! check_started_flag; then
    exit 10 # INITIALIZING
  fi

  if ! check_docker_running; then
    exit 20 # STOPPED
  fi

  check_containers
  container_status=$?

  check_certs
  cert_status=$?
  set -e

  if [ "$container_status" -eq 2 ]; then
    exit 20 # STOPPED
  elif [ "$cert_status" -eq 1 ]; then
    exit 30 # FETCHING_CERTIFICATES
  elif [ "$container_status" -eq 0 ] && [ "$cert_status" -eq 0 ]; then
    # Containers are running and certs are available, check if Jupyter is ready
    # Called as an `if` condition: a bare call that fails would end the script under set -e,
    # exiting 1 (reported as UNKNOWN) instead of 40 (STARTING).
    if check_jupyter_ready; then
      log_message "In-service: containers running, certs available, Jupyter responding"
      upload_certs_if_changed || true  # bookkeeping must never change the reported status
      exit 0 # IN_SERVICE
    else
      exit 40 # STARTING (containers up but Jupyter not ready)
    fi
  else
    exit 50 # OUT_OF_SERVICE
  fi
}

main