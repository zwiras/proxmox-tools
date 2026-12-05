# Proxmox Tools

Scripts for administering Proxmox VE. Each tool lives in its own directory under `scripts/` and includes its installation instructions.

## Available tools

| Tool | Purpose |
| --- | --- |
| [LXC Application Updates](scripts/lxc-app-updates/README.md) | Checks running LXC containers for application updates and alerts all enabled Proxmox notification targets. Cron checks applications daily at 06:00 and checks for new revisions of the upstream checker on Mondays at 06:15, in the host time zone. |

Follow the [LXC Application Updates installation guide](scripts/lxc-app-updates/README.md#1-install-the-files) to install from GitHub and configure notifications on your Proxmox node.
