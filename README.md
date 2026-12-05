# Proxmox Tools

Scripts for administering Proxmox VE. Each tool lives in its own directory under `scripts/` and includes its installation instructions.

## Available tools

| Tool | Purpose |
| --- | --- |
| [LXC Application Updates](scripts/lxc-app-updates/README.md) | Checks running LXC containers and sends a full report to all enabled Proxmox notification targets daily at 06:00. It checks for new revisions of the upstream checker on Mondays at 06:15. Both jobs use the host time zone. |

Follow the [LXC Application Updates installation guide](scripts/lxc-app-updates/README.md#1-install-the-files) to install from GitHub and configure notifications on your Proxmox node.
