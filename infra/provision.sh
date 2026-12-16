#!/bin/bash
# infra/provision.sh – VM provisioning script (run once as root on the VM, idempotent).
#
# Usage:
#   sudo bash provision.sh base       # phase 1: docker, swap, ssh hardening
#   sudo bash provision.sh lock-root  # phase 2: disable root login (after deploy user exists)
#
# APD24: deploy user is deferred. Phase 1 runs as ubuntu.
# Tracing is disabled. Never sources .env. Never prints secrets.

set -euo pipefail

PHASE="${1:-}"

if [ -z "$PHASE" ]; then
    echo "Usage: $0 {base|lock-root}" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

check_compose_version() {
    local version_str
    version_str=$(docker compose version --short 2>/dev/null || true)
    if [ -z "$version_str" ]; then
        echo "ERROR: docker compose not found or not working." >&2
        exit 1
    fi
    # Extract major.minor
    local major minor
    major=$(echo "$version_str" | cut -d. -f1)
    minor=$(echo "$version_str" | cut -d. -f2)
    if [ "$major" -lt 2 ] || { [ "$major" -eq 2 ] && [ "$minor" -lt 24 ]; }; then
        echo "ERROR: docker compose version $version_str is older than 2.24. Install from Docker's apt repo." >&2
        exit 1
    fi
    echo "docker compose version $version_str (ok)"
}

# ---------------------------------------------------------------------------
# Phase: base
# ---------------------------------------------------------------------------

if [ "$PHASE" = "base" ]; then

    echo "=== Phase: base ==="

    # 1. Check ubuntu is in docker group (add if not)
    if id -nG ubuntu 2>/dev/null | grep -qw docker; then
        echo "ubuntu is already in the docker group"
    else
        echo "Adding ubuntu to the docker group"
        usermod -aG docker ubuntu
    fi

    # 2. Set timezone
    echo "Setting timezone to Europe/Amsterdam"
    timedatectl set-timezone Europe/Amsterdam

    # 3. Create 4 GB swapfile with vm.swappiness=10
    if [ -f /swapfile ]; then
        echo "Swapfile already exists, skipping creation"
    else
        echo "Creating 4 GB swapfile"
        fallocate -l 4G /swapfile
        chmod 600 /swapfile
        mkswap /swapfile
        swapon /swapfile
        echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi

    # Set vm.swappiness=10 (idempotent via sysctl.d)
    if ! grep -q 'vm.swappiness' /etc/sysctl.d/99-tender-copilot.conf 2>/dev/null; then
        echo 'vm.swappiness=10' >> /etc/sysctl.d/99-tender-copilot.conf
        sysctl -p /etc/sysctl.d/99-tender-copilot.conf
    fi

    # 4. Install docker.io and docker-compose-v2, unless docker is already there
    # (Ubuntu's docker.io conflicts with Docker CE)
    if command -v docker >/dev/null 2>&1; then
        echo "docker already installed (ok): $(docker --version)"
    else
        echo "Installing docker.io and docker-compose-v2"
        apt-get update -qq
        apt-get install -y docker.io docker-compose-v2
    fi

    # Check compose version >= 2.24
    check_compose_version

    # 5. Create directory structure under /srv/tender-copilot
    echo "Creating /srv/tender-copilot directory structure"
    for dir in \
        /srv/tender-copilot/releases \
        /srv/tender-copilot/shared/backups \
        /srv/tender-copilot/shared/snapshot \
        /srv/tender-copilot/shared/embeddings \
        /srv/tender-copilot/shared/eval_results \
        /srv/tender-copilot/shared/data/documents \
        /srv/tender-copilot/shared/data/raw/notices; do
        mkdir -p "$dir"
        chown ubuntu:ubuntu "$dir"
        chmod 700 "$dir"
    done
    # Also set the top-level dirs
    chown ubuntu:ubuntu /srv/tender-copilot /srv/tender-copilot/releases \
        /srv/tender-copilot/shared
    chmod 700 /srv/tender-copilot /srv/tender-copilot/releases \
        /srv/tender-copilot/shared

    # 6. Check unattended-upgrades is enabled
    if dpkg -l unattended-upgrades 2>/dev/null | grep -q '^ii'; then
        echo "unattended-upgrades is installed (ok)"
    else
        echo "WARNING: unattended-upgrades is not installed. Installing now."
        apt-get install -y unattended-upgrades
    fi
    if [ -f /etc/apt/apt.conf.d/20auto-upgrades ]; then
        echo "auto-upgrades config exists (ok)"
    else
        echo "WARNING: /etc/apt/apt.conf.d/20auto-upgrades not found; enabling now"
        echo 'APT::Periodic::Update-Package-Lists "1";' \
            > /etc/apt/apt.conf.d/20auto-upgrades
        echo 'APT::Periodic::Unattended-Upgrade "1";' \
            >> /etc/apt/apt.conf.d/20auto-upgrades
    fi

    # 7. Write SSH hardening config
    echo "Writing /etc/ssh/sshd_config.d/10-tender-copilot.conf"
    cat > /etc/ssh/sshd_config.d/10-tender-copilot.conf << 'EOF'
# Tender Copilot SSH hardening (base phase)
# AllowUsers is set in the lock-root phase after a deploy user is created.
PasswordAuthentication no
KbdInteractiveAuthentication no
EOF

    # Validate config before reloading
    sshd -t
    systemctl reload ssh

    echo "=== Phase base complete ==="
    exit 0
fi

# ---------------------------------------------------------------------------
# Phase: lock-root (deferred; APD24 – run only after deploy user exists)
# ---------------------------------------------------------------------------

if [ "$PHASE" = "lock-root" ]; then

    echo "=== Phase: lock-root ==="

    # Verify deploy user exists before locking root
    if ! id deploy >/dev/null 2>&1; then
        echo "ERROR: deploy user does not exist. Create it before running lock-root." >&2
        exit 1
    fi

    # Rewrite the sshd drop-in with PermitRootLogin no and AllowUsers deploy
    cat > /etc/ssh/sshd_config.d/10-tender-copilot.conf << 'EOF'
# Tender Copilot SSH hardening (lock-root phase)
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
AllowUsers deploy
EOF

    # Validate config before reloading
    sshd -t
    systemctl reload ssh

    echo "=== Phase lock-root complete ==="
    exit 0
fi

echo "ERROR: Unknown phase '$PHASE'. Use 'base' or 'lock-root'." >&2
exit 1
