#!/usr/bin/env bash
# Rebuild the running services on fresh base images, and roll back if they
# don't come up healthy. It never changes the checked-out code or uv.lock.
#
#   sudo deploy/nightly-rebuild.sh                      rebuild now
#   sudo deploy/nightly-rebuild.sh install [TIMEZONE]   run nightly at 03:30
#   sudo deploy/nightly-rebuild.sh uninstall            stop running nightly
set -euo pipefail

self=$(realpath "${BASH_SOURCE[0]}")
repo=$(dirname "$(dirname "$self")")
unit=surf-mcp-rebuild
units=/etc/systemd/system
cd "$repo"

# Every profile is enabled so that running services are found however they were
# started. Commands below always name services, so nothing extra gets started.
dc() { docker compose --profile '*' "$@"; }

install_timer() {
    local when="*-*-* 03:30:00${1:+ $1}"
    systemd-analyze calendar "$when" # stops here if the timezone is wrong
    cat >"$units/$unit.service" <<EOF
[Unit]
Description=Rebuild surf-mcp on fresh base images
Wants=network-online.target
After=network-online.target docker.service

[Service]
Type=oneshot
Environment=HOME=/root
ExecStart="$self"
TimeoutStartSec=1h
EOF
    cat >"$units/$unit.timer" <<EOF
[Unit]
Description=Rebuild surf-mcp every night

[Timer]
OnCalendar=$when
RandomizedDelaySec=15m
Persistent=true

[Install]
WantedBy=timers.target
EOF
    systemctl daemon-reload
    systemctl enable --now "$unit.timer"
    systemctl list-timers "$unit.timer" --no-pager
}

uninstall_timer() {
    systemctl disable --now "$unit.timer"
    rm -f "$units/$unit.service" "$units/$unit.timer"
    systemctl daemon-reload
}

fail() {
    echo "FAILED: $1" >&2
    local url=""
    if [[ -f .env ]]; then
        url=$(sed -n 's/^SURF_MCP_ALERT_URL=//p' .env | tail -n 1 | tr -d "\r\"'")
    fi
    if [[ -n $url ]]; then
        curl -fsS -m 20 -o /dev/null -d "surf-mcp nightly rebuild: $1" "$url" ||
            echo "Couldn't send the alert" >&2
    fi
    exit 1
}

rebuild() {
    exec 9>"/run/lock/$unit.lock"
    flock -n 9 || fail "another rebuild is still running"

    local listed service container current old
    listed=$(dc ps --services --status running) || fail "couldn't list the running services"
    if [[ -z $listed ]]; then
        echo "Nothing is running, so there is nothing to rebuild."
        return
    fi
    local -a services
    mapfile -t services <<<"$listed"

    # Keep the running images under a second tag, for rolling back.
    local -A image_name=()
    local -a stale=()
    for service in "${services[@]}"; do
        container=$(dc ps -q "$service") || fail "couldn't find the $service container"
        image_name[$service]=$(docker inspect -f '{{.Config.Image}}' "$container") ||
            fail "couldn't inspect $service"
        current=$(docker inspect -f '{{.Image}}' "$container") || fail "couldn't inspect $service"
        old=$(docker image inspect -f '{{.Id}}' "surf-mcp-previous:$service" 2>/dev/null || true)
        # They match after a rollback, and then the image is still needed.
        [[ -z $old || $old == "$current" ]] || stale+=("$old")
        docker tag "$current" "surf-mcp-previous:$service" ||
            fail "couldn't save the current $service image"
    done

    # Until `up`, the old containers keep running, so a failure here is harmless.
    dc pull --ignore-buildable "${services[@]}" ||
        fail "couldn't pull images; the old version is still running"
    dc build --pull --no-cache "${services[@]}" ||
        fail "the build failed; the old version is still running"

    if ! dc up -d --no-build --wait --wait-timeout 180 "${services[@]}"; then
        dc logs --tail 40 "${services[@]}" >&2 || true
        for service in "${services[@]}"; do
            docker tag "surf-mcp-previous:$service" "${image_name[$service]}" ||
                fail "the new version is unhealthy and $service couldn't be rolled back"
        done
        dc up -d --no-build --wait --wait-timeout 180 "${services[@]}" ||
            fail "the new version is unhealthy, and so is the old one; check the config files"
        fail "the new version was unhealthy, so the old one was put back"
    fi

    # Only this project's old images are removed. Docker refuses to remove any
    # that are still in use or tagged more than once.
    for old in "${stale[@]}"; do
        docker image rm "$old" >/dev/null 2>&1 || true
    done
    # Uncached builds still write to the build cache, which would fill the disk.
    docker builder prune -f --filter until=48h >/dev/null || true
    echo "Rebuilt and healthy: ${services[*]}"
}

case "${1:-}" in
    "") rebuild ;;
    install) install_timer "${2:-}" ;;
    uninstall) uninstall_timer ;;
    *)
        sed -n '2,7s/^# \{0,1\}//p' "$self"
        exit 2
        ;;
esac
