#!/bin/bash
# Sets up the JANUS sandbox system. Runs as root inside the janus-sandbox WSL system only.
# Started by sandbox/setup.py. Safe to run again.
set -euo pipefail

BOX_USER=sandbox
BOX_UID=1000
DOCKER_KEY=9DC858229FC7DD38854AE2D88D81803C0EBFCD88
GVISOR_KEY=6F1DF85E3A71C24918E727D56FC6D554E32BD943  # as served on 2026-12-29

if [ "$(id -u)" != 0 ] || [ "${WSL_DISTRO_NAME:-}" != janus-sandbox ]; then
    echo "Refusing to run: this must be root inside the janus-sandbox system." >&2
    exit 1
fi

as_box_user() {
    runuser -u "$BOX_USER" -- env -i HOME="/home/$BOX_USER" USER="$BOX_USER" \
        PATH=/usr/sbin:/usr/bin:/sbin:/bin XDG_RUNTIME_DIR="/run/user/$BOX_UID" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$BOX_UID/bus" \
        DOCKER_HOST="unix:///run/user/$BOX_UID/docker.sock" "$@"
}

get_key() { # address, expected fingerprint, name
    curl -fsSL "$1" -o "/root/$3.asc"
    local keys
    keys=$(gpg --show-keys --with-colons "/root/$3.asc")
    if [ "$(grep -c '^pub:' <<< "$keys")" != 1 ] || ! grep -q "^fpr:*$2:" <<< "$keys"; then
        echo "The $3 signing key has an unexpected fingerprint." >&2
        exit 1
    fi
    install -m 0644 "/root/$3.asc" "/etc/apt/keyrings/$3.asc"
}

configure_system() {
    # No Windows drives, no Windows programs, no GPU.
    cat > /etc/wsl.conf <<'EOF'
[boot]
systemd=true

[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[gpu]
enabled=false

[user]
default=sandbox
EOF

    export DEBIAN_FRONTEND=noninteractive
    apt-get update -q
    apt-get install -y -q --no-install-recommends ca-certificates curl gnupg uidmap dbus-user-session

    install -m 0755 -d /etc/apt/keyrings
    get_key https://download.docker.com/linux/ubuntu/gpg "$DOCKER_KEY" docker
    get_key https://gvisor.dev/archive.key "$GVISOR_KEY" gvisor
    cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "$VERSION_CODENAME")
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
    cat > /etc/apt/sources.list.d/gvisor.sources <<EOF
Types: deb
URIs: https://storage.googleapis.com/gvisor/releases
Suites: release
Components: main
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/gvisor.asc
EOF
    apt-get update -q
    apt-get install -y -q --no-install-recommends \
        docker-ce docker-ce-cli containerd.io docker-ce-rootless-extras runsc
    install -m 0755 /root/runsc_limited.py /usr/local/bin/runsc-limited
    install -m 0755 /root/sweep.sh /usr/local/bin/janus-sweep
    cat > /etc/systemd/user/janus-sweep.service <<'EOF'
[Service]
Type=oneshot
TimeoutStartSec=60
Environment=DOCKER_HOST=unix://%t/docker.sock
ExecStart=/usr/local/bin/janus-sweep
EOF
    cat > /etc/systemd/user/janus-sweep.timer <<'EOF'
[Timer]
OnActiveSec=15
OnUnitInactiveSec=15
AccuracySec=1

[Install]
WantedBy=default.target
EOF

    # Only the rootless Docker may run, never the one with administrator rights.
    systemctl disable --now docker.service docker.socket containerd.service
    systemctl mask docker.service docker.socket

    # The box user has no password, no sudo and no special groups.
    if ! id "$BOX_USER" >/dev/null 2>&1; then
        useradd --create-home --uid "$BOX_UID" --shell /bin/bash "$BOX_USER"
    fi
    passwd --lock "$BOX_USER"
    usermod --groups "" "$BOX_USER"
    loginctl enable-linger "$BOX_USER"

    # Without this, rootless Docker silently ignores the processor limit.
    install -m 0755 -d /etc/systemd/system/user@.service.d
    cat > /etc/systemd/system/user@.service.d/delegate.conf <<'EOF'
[Service]
Delegate=cpu cpuset io memory pids
EOF
}

configure_docker() {
    for _ in $(seq 30); do
        [ -S "/run/user/$BOX_UID/bus" ] && break
        sleep 1
    done
    as_box_user mkdir -p "/home/$BOX_USER/.config/docker"
    as_box_user tee "/home/$BOX_USER/.config/docker/daemon.json" >/dev/null <<'EOF'
{"runtimes": {"runsc": {"path": "/usr/local/bin/runsc-limited"}}}
EOF
    as_box_user dockerd-rootless-setuptool.sh install
    as_box_user systemctl --user enable docker.service
    as_box_user systemctl --user restart docker.service
    as_box_user systemctl --user enable --now janus-sweep.timer
    as_box_user docker pull -q "$1"
    as_box_user docker info --format \
        'Docker {{.ServerVersion}}, cgroup {{.CgroupDriver}} v{{.CgroupVersion}}, {{.SecurityOptions}}'
}

case "${1:-}" in
    system) configure_system ;;
    docker) configure_docker "${2:?image needed}" ;;
    *) echo "usage: provision.sh system | docker IMAGE" >&2; exit 2 ;;
esac
