#!/usr/bin/env python3
"""Read installed LXC application versions and submit Proxmox notifications."""

import argparse
from base64 import b64encode
from contextlib import contextmanager
from datetime import date
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import time
from urllib.request import Request, urlopen


EVENT = "lxc-app-updates"
NOTIFICATIONS_PATH = "/cluster/notifications"
STATE = Path("/var/lib/lxc-app-updates/notified.json")
APPROVED = Path("/var/lib/lxc-app-updates/approved.json")
NODE = socket.gethostname().split(".")[0]
REPOSITORY = "community-scripts/ProxmoxVE"
UPSTREAM_PATH = "tools/pve/update-apps.sh"
COMMITS_URL = f"https://api.github.com/repos/{REPOSITORY}/commits?sha=main&path={UPSTREAM_PATH}&per_page=1"
REPORT_PART_LIMIT = 1600
INVENTORY_CHECKS = {
    '''containers=$(pct list | tail -n +2 | awk '{print $0 " " $4}')''':
        '''inventory=$(pct list) || { echo "[ERROR] Failed to list LXC containers" >&2; exit 1; }
containers=$(printf '%s\\n' "$inventory" | tail -n +2 | awk '{print $0 " " $4}')''',
    '  if pct config "$container_id" | grep -qE "[^-][; ](${TAGS}).*"; then':
        '''  config=$(pct config "$container_id") || { echo "[ERROR] Could not read LXC $container_id configuration" >&2; continue; }
  if grep -qE "[^-][; ](${TAGS}).*" <<<"$config"; then''',
    '      if pct status "$cid" 2>/dev/null | grep -q "running"; then':
        '''      state=$(pct status "$cid") || { echo "[ERROR] Could not read LXC $cid status" >&2; continue; }
      if [[ "$state" == "status: running" ]]; then''',
}
SHA = re.compile(r"[a-f0-9]{40}")
VERSION = re.compile(r"(?:release/)?[vV]?(\d{1,12}(?:\.\d{1,12}){1,3})(?:\+[A-Za-z0-9.-]{1,60})?", re.ASCII)
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
UPSTREAM_BANNER = re.compile(
    r"^[ \t]*__[ \t]+_[ \t]+________[ \t]+__[ \t]+__[ \t]+__[ \t]+__[ \t]*\n"
    r"(?:[ \t/\\_|.,`]+\n){4}"
    r"[ \t]*/_/[ \t]*(?:\n|$)",
    re.MULTILINE,
)
UPDATE = re.compile(
    r"\[DRY-RUN\] Container (\d+) \(([A-Za-z0-9._-]+)\): update available "
    r"([^\s]{1,120}) → ([^\s]{1,120})"
)
PERL_NOTIFY = """
use strict;
use warnings;
use JSON qw(decode_json);
local $/;
my $data = decode_json(<STDIN>);
PVE::Notify::info('lxc-app-updates', $data, {
    type => 'lxc-app-updates', hostname => $data->{hostname},
});
"""


def command(*args, input_text=None, timeout=20):
    result = subprocess.run(
        args, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", timeout=timeout, check=True,
    )
    return result.stdout.strip()


def require_inventory_success(script):
    lines = script.splitlines()
    for original, replacement in INVENTORY_CHECKS.items():
        if lines.count(original) == 1:
            lines[lines.index(original)] = replacement
        elif original in lines or script.count(replacement) != 1:
            raise ValueError(f"Could not verify an LXC inventory command in update-apps.sh: {original.strip()}")
    return "\n".join(lines) + "\n"


def prepare_upstream(script):
    # The reviewed check uses only these logging helpers from the shared bootstrap.
    guards = {
        'source <(curl -fsSL "${_CS_CORE_URL}/core/core.func")':
            'msg_info() { printf "%s\\n" "$*"; }\nmsg_ok() { msg_info "$@"; }\nmsg_error() { msg_info "$@" >&2; }',
        'source <(curl -fsSL "${_CS_CORE_URL}/api/api.func") 2>/dev/null || true': '',
        'declare -f init_tool_telemetry &>/dev/null && init_tool_telemetry "update-apps" "pve"': '',
        'LOG_DIR="/usr/local/community-scripts/update_apps"': 'LOG_DIR="${LXC_APP_CHECK_TMPDIR:?}"',
        '  repair_update_url "$container"': '  : # Leave /usr/bin/update as-is.',
        '    pct start $container': '    continue # Skip a container stopped during the scan.',
        '    pct set "$container" --cores "$build_cpu" --memory "$build_ram"':
            '    echo "Expected dry-run before changing resources" >&2; exit 1',
        '  whiptail --title "LXC Container Update" --msgbox "No LXC containers available!" 10 60':
            '  echo "No LXC containers available!"',
    }
    lines = script.splitlines()
    for original, replacement in guards.items():
        if lines.count(original) != 1:
            raise ValueError(f"The layout of update-apps.sh changed. Review this line: {original.strip()}")
        lines[lines.index(original)] = replacement
    boundary = '  #4) Update service, using the update command'
    if lines.count(boundary) != 1:
        raise ValueError("Could not find the start of the update section in update-apps.sh")
    lines = lines[:lines.index(boundary)]
    lines.extend(['  echo "Expected dry-run before application update" >&2', '  exit 1',
                  'done', 'printf "Dry-run complete.\\n"'])
    return require_inventory_success("\n".join(lines) + "\n")


def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def fetch(url, accept):
    request = Request(url, headers={"User-Agent": EVENT, "Accept": accept})
    with urlopen(request, timeout=20) as response:
        content = response.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError("The GitHub response exceeded 1 MiB")
    return content.decode("utf-8")


def approve_upstream(revision):
    if not SHA.fullmatch(revision):
        raise ValueError("Provide the full 40-character SHA of the reviewed commit")
    url = f"https://raw.githubusercontent.com/{REPOSITORY}/{revision}/{UPSTREAM_PATH}"
    prepared = prepare_upstream(fetch(url, "text/plain"))
    command("/bin/bash", "-n", input_text=prepared)
    write_json(APPROVED, {"sha": revision, "script": prepared})
    print(f"Approved update-apps.sh at revision {revision}")


def upstream_updates():
    revision = json.loads(fetch(COMMITS_URL, "application/vnd.github+json"))[0]["sha"]
    if not SHA.fullmatch(revision):
        raise ValueError("GitHub returned an invalid SHA")
    current = read_json(APPROVED, {}).get("sha")
    if revision == current:
        print(f"The approved revision of update-apps.sh is up to date ({revision})")
        return []
    base = f"https://github.com/{REPOSITORY}"
    link = f"{base}/compare/{current}...{revision}" if current else f"{base}/blob/{revision}/{UPSTREAM_PATH}"
    message = (f"A revision of update-apps.sh is ready for review\n{link}\n"
               f"After reviewing it, run /usr/local/sbin/lxc-app-updates --approve-upstream {revision}")
    print(message)
    return [("upstream/update-apps.sh", revision, message)]


def version_key(value):
    match = VERSION.fullmatch(value)
    if not match:
        raise ValueError("expected a version number such as 1.2.3")
    parts = tuple(map(int, match[1].split(".")))
    return parts + (0,) * (4 - len(parts))


def format_scan_report(output, scan_error=None):
    available = 0
    errors = [scan_error] if scan_error else []
    skipped = 0
    lines = output.splitlines()
    completed_lines = lines[:-1] if scan_error and not output.endswith("\n") else lines
    for index, raw_line in enumerate(completed_lines):
        line = raw_line.strip()
        match = UPDATE.fullmatch(line)
        if match:
            vmid, app, current, latest = match.groups()
            try:
                installed_version, latest_version = version_key(current), version_key(latest)
                if latest_version > installed_version:
                    available += 1
                elif latest_version < installed_version:
                    lines[index] = raw_line.replace("update available", "installed version is newer", 1)
                else:
                    lines[index] = raw_line.replace("update available", "versions are equivalent", 1)
            except ValueError as error:
                errors.append(f"LXC {vmid} {app}: {error} ({current} → {latest})")
        elif line.startswith("[ERROR]"):
            errors.append(line)
        elif line.startswith("[DRY-RUN]") and "no check_for_gh_release found" in line:
            skipped += 1
        elif line.startswith("[DRY-RUN]") and "): up to date (" not in line:
            errors.append(line)
    summary = f"Available updates: {available}. Skipped: {skipped}. Errors: {len(errors)}."
    reported_lines = {line.strip() for line in lines}
    details = [error for error in errors if error not in reported_lines]
    report = "\n".join(part for part in ("\n".join(lines).rstrip(), summary, *details) if part)
    return report, errors


def scan():
    approved = read_json(APPROVED, {})
    if not approved:
        raise ValueError("An approved revision is required. Run --check-upstream and review the reported commit")
    print(f"Checking LXC containers with the approved revision of update-apps.sh ({approved['sha']})")
    env = dict(os.environ, var_container="all_running", var_skip_confirm="yes",
               var_dry_run="yes", var_backup="no", var_unattended="no", var_auto_reboot="no")
    env.pop("BASH_ENV", None)
    with TemporaryDirectory(prefix=EVENT) as directory:
        script = Path(directory) / "update-apps.sh"
        script.write_text(require_inventory_success(approved["script"]), encoding="utf-8")
        env["LXC_APP_CHECK_TMPDIR"] = directory
        try:
            result = subprocess.run(
                ["/bin/bash", str(script)], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                timeout=25 * 60, check=False,
            )
        except subprocess.TimeoutExpired as error:
            output = (error.output or b"").decode("utf-8", errors="replace")
            status = None
        else:
            output = result.stdout
            status = result.returncode
    output = ANSI.sub("", output)
    no_selection = ("No LXC containers available!", "No containers matched the selection criteria")
    if status == 234 and any(message in output for message in no_selection):
        scan_error = None
    elif status is None:
        scan_error = "update-apps.sh timed out before it completed the check"
    elif status or "Dry-run complete." not in output.splitlines():
        scan_error = f"update-apps.sh did not complete its check (exit status {status})"
    else:
        scan_error = None
    return format_scan_report(output, scan_error)


def sync_notification_targets():
    path = f"{NOTIFICATIONS_PATH}/matchers"
    matcher_path = f"{path}/{EVENT}"
    field = f"exact:type={EVENT}"
    for attempt in range(2):
        targets = json.loads(command("pvesh", "get", f"{NOTIFICATIONS_PATH}/targets", "--output-format", "json"))
        enabled = sorted({target["name"] for target in targets if target.get("disable") in (None, False, "0")})
        matchers = json.loads(command("pvesh", "get", path, "--output-format", "json"))
        matcher = next((item for item in matchers if item["name"] == EVENT), None)
        target_options = [option for name in enabled for option in ("--target", name)]

        if not enabled:
            if matcher is None or (not matcher.get("target") and matcher.get("disable") in (True, "1")):
                return enabled
            update = ("set", matcher_path, "--disable", "1", "--delete", "target")
        elif matcher is None:
            update = ("create", path, "--name", EVENT, "--match-field", field, *target_options)
        else:
            # Migrate the previous single-target matcher and restore its event filter if needed.
            obsolete_filters = ("expression", "match-calendar", "match-severity", "invert-match")
            delete_options = [option for key in obsolete_filters if matcher.get(key) for option in ("--delete", key)]
            if (sorted(matcher.get("target") or []) == enabled and matcher.get("disable") in (None, False, "0")
                    and matcher.get("match-field") == [field] and not delete_options):
                return enabled
            update = ("set", matcher_path, "--match-field", field, "--disable", "0", *target_options, *delete_options)

        try:
            command("pvesh", *update)
        except subprocess.CalledProcessError:
            if attempt == 1:
                raise
            # Another node may have created the matcher or changed the available targets.
        else:
            return enabled


def notify(message):
    targets = sync_notification_targets()
    if not targets:
        raise ValueError("No enabled Proxmox notification targets are configured")
    payload = json.dumps({"hostname": NODE, "message": message})
    command("perl", "-MPVE::Notify", "-e", PERL_NOTIFY, input_text=payload, timeout=90)
    print(f"Proxmox notification targets: {', '.join(targets)}")


def format_discord_webhook(target):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", target):
        raise ValueError("Provide a valid Proxmox webhook target name")
    template = {
        "content": "{{ escape title }}\n```\n{{ escape message }}\n```",
        "allowed_mentions": {"parse": []},
    }
    body = b64encode(json.dumps(template, separators=(",", ":")).encode("utf-8")).decode("ascii")
    command("pvesh", "set", f"{NOTIFICATIONS_PATH}/endpoints/webhook/{target}", "--body", body)
    print(f"Updated the Discord webhook body for {target}")


def send_report(report):
    report = "\n".join(
        line for line in UPSTREAM_BANNER.sub("", report).splitlines()
        if not line.lstrip().startswith("[INFO]")
    )
    parts = []
    while report:
        # Leave space for the title and code fences in Discord webhook bodies.
        prefix = report[:REPORT_PART_LIMIT].encode("utf-16-le")[:2 * REPORT_PART_LIMIT].decode("utf-16-le", errors="ignore")
        end = len(prefix)
        if end < len(report):
            end = prefix.rfind("\n") + 1 or end
        parts.append(report[:end])
        report = report[end:]
    for index, part in enumerate(parts, start=1):
        if len(parts) > 1:
            part = f"LXC report ({index}/{len(parts)})\n{part}"
        notify(part)


@contextmanager
def locked_state():
    import fcntl

    STATE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with STATE.with_suffix(".lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield read_json(STATE, {})


def send_upstream_updates(updates, state):
    header = f"LXC application check | {NODE}"
    now = int(time())
    pending = []
    for row in updates:
        key, version, _ = row
        previous = state.get(key, {})
        if not isinstance(previous, dict) or previous.get("version") != version:
            pending.append(row)
            continue
        submitted_at = previous.get("submitted_at", 0)
        if date.fromtimestamp(now).isocalendar()[:2] > date.fromtimestamp(submitted_at).isocalendar()[:2]:
            pending.append(row)
    if not pending:
        sync_notification_targets()
    while pending:
        message = header
        batch = []
        for key, version, line in pending:
            if len(message) + len(line) + 2 > 1400 and batch:
                break
            message += "\n\n" + line
            batch.append((key, version))
        notify(message)
        state.update({key: {"version": version, "submitted_at": now} for key, version in batch})
        write_json(STATE, state)
        print(f"Submitted {len(batch)} alerts to Proxmox")
        pending = pending[len(batch):]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--notify", action="store_true", help="check for updates and send the full report through Proxmox")
    modes.add_argument("--test-notification", action="store_true", help="send a test notification using the alert event type")
    modes.add_argument("--format-discord-webhook", metavar="TARGET", help="set the Discord message body on a Proxmox webhook target")
    modes.add_argument("--check-upstream", action="store_true", help="report a new update-apps.sh revision for review")
    modes.add_argument("--approve-upstream", metavar="SHA", help="approve a reviewed commit of update-apps.sh")
    args = parser.parse_args()
    if args.test_notification:
        notify(f"LXC application update notification test | {NODE}")
        print("Submitted the test notification to Proxmox. Check the listed destinations.")
    elif args.format_discord_webhook is not None:
        format_discord_webhook(args.format_discord_webhook)
    elif args.approve_upstream is not None:
        with locked_state():
            approve_upstream(args.approve_upstream)
    elif args.check_upstream:
        with locked_state() as state:
            send_upstream_updates(upstream_updates(), state)
    else:
        with locked_state() as state:
            report, errors = scan()
            print(report)
            if args.notify:
                send_report(report)
        if errors:
            sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(f"Command {error.cmd[0]} failed: {error.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.TimeoutExpired) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
