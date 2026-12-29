#!/bin/bash
# Removes boxes that outlived their time, in case JANUS died. Installed by provision.sh and
# run every 15 seconds by the box user's systemd, outside every box.
set -euo pipefail

docker ps --all --quiet --filter label=janus.seconds | while read -r id; do
    facts=$(docker inspect --format '{{.Created}} {{index .Config.Labels "janus.seconds"}}' "$id") || continue
    read -r created seconds <<< "$facts"
    age=$(( $(date +%s) - $(date --date "$created" +%s) ))
    if [ "$age" -gt "$seconds" ]; then
        docker rm --force "$id" || true  # one stuck box must not block the rest
    fi
done
