#!/bin/bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    printf '%s\n' 'Run the installer as root on a Proxmox node.' >&2
    exit 1
fi

cd -- "$(dirname -- "$0")"

case "${1:-}" in
    '')
        if [[ ! -d /etc/pve ]] || ! command -v pct >/dev/null; then
            printf '%s\n' 'Could not detect a Proxmox VE environment.' >&2
            exit 1
        fi
        install -d /usr/local/lib/lxc-app-updates/lxc_checks
        install -m 0644 lxc_checks/*.py /usr/local/lib/lxc-app-updates/lxc_checks/
        install -m 0755 lxc-app-updates.py /usr/local/lib/lxc-app-updates/lxc-app-updates.py
        mkdir -p /etc/pve/notification-templates/default
        cp lxc-app-updates-subject.txt.hbs lxc-app-updates-body.txt.hbs /etc/pve/notification-templates/default/
        ln -sfnT /usr/local/lib/lxc-app-updates/lxc-app-updates.py /usr/local/sbin/lxc-app-updates
        printf '%s\n' 'Installed the script. Follow the README to test your enabled Proxmox notification targets.'
        ;;
    --enable-cron)
        if [[ ! -x /usr/local/sbin/lxc-app-updates ]]; then
            printf '%s\n' 'Run bash install.sh first.' >&2
            exit 1
        fi
        if [[ ! -s /var/lib/lxc-app-updates/approved.json ]]; then
            printf '%s\n' 'Review and approve a revision of update-apps.sh as described in the README.' >&2
            exit 1
        fi
        if ! systemctl is-active --quiet cron; then
            printf '%s\n' 'Start the cron service with systemctl enable --now cron.' >&2
            exit 1
        fi
        install -m 0644 lxc-app-updates.cron /etc/cron.d/lxc-app-updates
        printf '%s\n' 'Installed /etc/cron.d/lxc-app-updates. Application checks run daily at 06:00. Upstream checks run Mondays at 06:15. Both use the host time zone.'
        ;;
    *)
        printf '%s\n' 'Usage: bash install.sh [--enable-cron]' >&2
        exit 2
        ;;
esac
