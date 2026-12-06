# Proxmox notifications for LXC application updates

Run the script as `root` on a Proxmox VE node. The daily job runs a local copy of an approved [update-apps.sh commit](https://github.com/community-scripts/ProxmoxVE/blob/main/tools/pve/update-apps.sh) in dry-run mode for running LXC containers. The copy retains the check logic and skips the Community Scripts startup downloads. During the check, it fetches application and release metadata. Each Monday, a separate job checks for changes to `update-apps.sh` on GitHub and sends a review link to your enabled notification targets when a newer revision is available.

The base scan uses the Community Scripts dry-run implementation. Requirements include Python 3, access to GitHub, cron, and at least one enabled Proxmox notification target.

### Additional application checks

When Community Scripts skips version detection for a supported application, a module in [`lxc_checks/`](lxc_checks/) checks it instead. Modules run on the Proxmox node and use `pct exec` to read local data or query a registry with the LXC's Docker CLI. Application release checks query GitHub. Package checks refresh repository indexes and simulate upgrades. Image checks read registry manifests without pulling image layers. The checks use Proxmox and the software already installed inside each container.

| Application | Components checked |
| --- | --- |
| WireGuard | APT or APK packages and WGDashboard releases when WGDashboard is installed. |
| Docker | APT or APK packages and the registry tags of running containers. |
| NPMplus | Alpine Docker packages and the NPMplus service image from the Compose configuration loaded in `/opt`, including overrides. |
| AdGuard Home | The installed binary and the latest stable GitHub release. |
| OpenProject | A simulation of the Community Scripts update command for the installed `openproject` package. |
| Jellyfin | Installed Jellyfin and Jellyfin FFmpeg packages from APT. Intel dependencies distributed separately on GitHub are outside this check. |

To add a check, place a module in `lxc_checks/` and register its Community Scripts slug in `lxc_checks/__init__.py`. Install the entire tool directory when upgrading so the entry point has access to its modules.

Docker image checks query the registry with the configured Docker credentials and an empty local manifest cache. They require a registry manifest for the running image's platform. With Docker's containerd image store, the check skips an image if Docker cannot expose the running container's manifest digest.

## 1. Install the files

Run the following on the Proxmox node as `root` to download and install from the public GitHub repository. The command keeps you in the extracted directory for the remaining setup steps.

```bash
download_dir=$(mktemp -d) &&
  curl -fsSL https://github.com/zwiras/proxmox-tools/archive/refs/heads/main.tar.gz -o "$download_dir/proxmox-tools.tar.gz" &&
  tar -xzf "$download_dir/proxmox-tools.tar.gz" -C "$download_dir" &&
  cd "$download_dir/proxmox-tools-main/scripts/lxc-app-updates" &&
  bash install.sh
```

For a private repository, clone it with your GitHub credentials or download the archive through your signed-in browser. Then open `scripts/lxc-app-updates` on the node and run the installer.

```bash
bash install.sh
```

For a cluster, install the script and cron jobs on each node whose containers you want to monitor. The notification matcher is shared across the cluster.

## 2. Test notifications

The script reads all enabled targets from `Datacenter → Notifications → Notification Targets`. This includes enabled built-in targets such as `mail-to-root`. Both scheduled jobs refresh the `lxc-app-updates` matcher even when there are no alerts. If all targets are disabled, the script clears the matcher's target list and disables it until a target is enabled again. Run the test and check the destinations listed in its output.

```bash
/usr/local/sbin/lxc-app-updates --test-notification
```

If the message does not arrive at a destination, use the `Test` button next to that target in the Proxmox UI. If the target's test works, check the `lxc-app-updates` matcher, both templates, and the Proxmox system journal.

If a Discord webhook shows only the title, run this once with the name of your Proxmox webhook target. The target needs a `Content-Type: application/json` header. The command updates the body template for all notifications sent through that target.

```bash
/usr/local/sbin/lxc-app-updates --format-discord-webhook YOUR_DISCORD_TARGET
/usr/local/sbin/lxc-app-updates --test-notification
```

## 3. Approve the first revision and enable cron

After the test message arrives, check which revision is available.

```bash
/usr/local/sbin/lxc-app-updates --check-upstream
```

Review the linked code and replace `FULL_SHA` with the full commit SHA from the report. Approval downloads the file at that commit, prepares a copy for dry-run checks, and verifies its syntax. If preparation fails, the previously approved copy remains available.

```bash
/usr/local/sbin/lxc-app-updates --approve-upstream FULL_SHA
/usr/local/sbin/lxc-app-updates
```

After checking the report, enable the cron jobs. Application checks run daily at 06:00 and upstream revision checks run on Mondays at 06:15, both in the host time zone. For future revisions, review the changes linked in the notification and approve the reported SHA with the same command.

```bash
/usr/local/sbin/lxc-app-updates --notify
bash install.sh --enable-cron
cat /etc/cron.d/lxc-app-updates
journalctl -t lxc-app-updates -n 50 --no-pager
```

The daily notification includes available updates, up-to-date containers, skipped checks, errors, and totals. The upstream banner and `[INFO]` lines appear only in terminal output and logs. Reports are sent even when no updates are available. Long reports are split into numbered messages and submitted together after refreshing the notification targets. The daily scan stops at 27 minutes, and all report parts share the remaining time before the cron limit. If the scan fails or times out after starting, the report includes the results produced up to that point and the script exits with status `2` after submitting the report. The summary compares supported versions numerically, including `v1.2.3`, `1.2.3.4`, and `release/1.2.3`.

Proxmox accepts notification requests without confirming delivery to each destination. The script reminds you about unapproved upstream revisions once per calendar week in the host time zone. The notification state and the approved script copy are stored in `/var/lib/lxc-app-updates`.
