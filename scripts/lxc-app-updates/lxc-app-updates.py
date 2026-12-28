#!/usr/bin/env python3
"""Read installed LXC application versions and submit Proxmox notifications."""

import argparse
from base64 import b64encode
from contextlib import contextmanager
from datetime import date
from functools import lru_cache, partial
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, time
from urllib.request import Request, urlopen

from lxc_checks import CHECKS
from lxc_checks.common import Result, version_key


EVENT = "lxc-app-updates"
NOTIFICATIONS_PATH = "/cluster/notifications"
STATE = Path("/var/lib/lxc-app-updates/notified.json")
APPROVED = Path("/var/lib/lxc-app-updates/approved.json")
NODE = socket.gethostname().split(".")[0]
REPOSITORY = "community-scripts/ProxmoxVE"
UPSTREAM_PATH = "tools/pve/update-apps.sh"
COMMITS_URL = f"https://api.github.com/repos/{REPOSITORY}/commits?sha=main&path={UPSTREAM_PATH}&per_page=1"
REPORT_PART_LIMIT = 1600
UPSTREAM_SCAN_TIMEOUT = 25 * 60
# Leave time to send the report and log errors before cron's 30-minute cap.
SCAN_TIMEOUT = 27 * 60
DAILY_RUN_TIMEOUT = 29 * 60 + 50
LXC_TAG_PARSE = "awk '/^tags:/ {print $2}'"
LXC_TAG_MATCH = r'''tr ';' '\n' | grep -qxE "${TAGS}"'''
LXC_CONFIG_CHECK = (
    '  config=$(pct config "$container_id") || '
    '{ echo "[ERROR] Could not read LXC $container_id configuration" >&2; continue; }'
)
INVENTORY_CHECKS = {
    ('''containers=$(pct list | tail -n +2 | awk '{print $0 " " $4}')''',):
        '''inventory=$(pct list) || { echo "[ERROR] Failed to list LXC containers" >&2; exit 1; }
containers=$(printf '%s\\n' "$inventory" | tail -n +2 | awk '{print $0 " " $4}')''',
    (
        f'  if pct config "$container_id" | {LXC_TAG_PARSE} | {LXC_TAG_MATCH}; then',
        '  if pct config "$container_id" | grep -qE "[^-][; ](${TAGS}).*"; then',
        LXC_CONFIG_CHECK + '\n  if grep -qE "[^-][; ](${TAGS}).*" <<<"$config"; then',
    ): LXC_CONFIG_CHECK + f'\n  if {LXC_TAG_PARSE} <<<"$config" | {LXC_TAG_MATCH}; then',
    ('      if pct status "$cid" 2>/dev/null | grep -q "running"; then',):
        '''      state=$(pct status "$cid") || { echo "[ERROR] Could not read LXC $cid status" >&2; continue; }
      if [[ "$state" == "status: running" ]]; then''',
}
SHA = re.compile(r"[a-f0-9]{40}")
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
SKIPPED_RELEASE_CHECK = re.compile(
    r"\[DRY-RUN\] Container (\d+) \(([A-Za-z0-9._-]+)\): no check_for_gh_release found.*"
)
PERL_NOTIFY = r"""
use strict;
use warnings;
use JSON qw(decode_json);
local $/;
my $report = decode_json(<STDIN>);
my $hostname = $report->{hostname};
my $messages = $report->{messages};
my $failed = 0;
for my $index (0 .. $#$messages) {
    my $submitted = eval {
        PVE::Notify::info('lxc-app-updates', {hostname => $hostname, message => $messages->[$index]}, {
            type => 'lxc-app-updates', hostname => $hostname,
        });
        1;
    };
    if (!$submitted) {
        my $error = "$@";
        $error =~ s/\s+\z//;
        my $part = $index + 1;
        warn "Could not submit notification part $part/" . scalar(@$messages) . ": $error\n";
        $failed = 1;
    }
}
exit $failed;
"""


def command(*args, input_text=None, timeout=20):
    result = subprocess.run(
        args, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace", timeout=timeout, check=True,
    )
    return result.stdout.strip()


def require_inventory_success(script):
    # Surround each match with newlines so only complete command blocks match.
    script = "\n" + "\n".join(script.splitlines()) + "\n"
    for originals, replacement in INVENTORY_CHECKS.items():
        candidates = [f"\n{block}\n" for block in (*originals, replacement)]
        matches = [block for block in candidates if block in script]
        if len(matches) != 1 or script.find(matches[0], script.index(matches[0]) + 1) != -1:
            raise ValueError(f"Could not verify an LXC inventory command in update-apps.sh: {originals[0].strip()}")
        script = script.replace(matches[0], candidates[-1], 1)
    return script[1:]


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
        if original == '  repair_update_url "$container"':
            matches = [
                index for index, line in enumerate(lines)
                if line.lstrip(" \t") == original.lstrip(" \t")
            ]
        else:
            matches = [index for index, line in enumerate(lines) if line == original]
        if len(matches) != 1:
            raise ValueError(f"The layout of update-apps.sh changed. Review this line: {original.strip()}")
        lines[matches[0]] = replacement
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


@lru_cache(maxsize=None)
def latest_release(repository):
    url = f"https://api.github.com/repos/{repository}/releases/latest"
    return json.loads(fetch(url, "application/vnd.github+json"))["tag_name"]


def completed_scan_lines(output, scan_error):
    lines = output.splitlines()
    return lines[:-1] if scan_error and not output.endswith("\n") else lines


class ScanDeadlineExceeded(Exception):
    """The daily scan must stop so its report can be sent."""


def raise_scan_deadline(_signal, _frame):
    raise ScanDeadlineExceeded


@contextmanager
def extension_time_limit(deadline):
    previous_handler = signal.signal(signal.SIGALRM, raise_scan_deadline)
    try:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ScanDeadlineExceeded
        signal.setitimer(signal.ITIMER_REAL, remaining)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)


def check_skipped_applications(output, scan_error, deadline):
    pending = {}
    for line in completed_scan_lines(output, scan_error):
        match = SKIPPED_RELEASE_CHECK.fullmatch(line.strip())
        if match and match[2] in CHECKS:
            vmid, app = match.groups()
            pending[vmid, app] = CHECKS[app]
    if not pending:
        return {}

    results = {}
    completed = set()
    try:
        with extension_time_limit(deadline):
            for (vmid, app), check in pending.items():
                execute = partial(command, "pct", "exec", vmid, "--", "env", "LC_ALL=C")
                key = vmid, app
                results[key] = []
                results[key].extend(check(execute, latest_release))
                completed.add(key)
    except ScanDeadlineExceeded:
        status = "error"
        for key in pending:
            if key not in completed:
                results.setdefault(key, []).append(
                    Result("Application check", status, "not completed before the daily scan deadline")
                )
                status = "skipped"
    return results


def format_scan_report(output, scan_error=None, *, extra_checks=None):
    available = 0
    errors = [scan_error] if scan_error else []
    skipped = 0
    lines = output.splitlines()
    extra_checks = extra_checks or {}
    for index, raw_line in enumerate(completed_scan_lines(output, scan_error)):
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
        elif skipped_check := SKIPPED_RELEASE_CHECK.fullmatch(line):
            vmid, app = skipped_check.groups()
            results = extra_checks.get((vmid, app))
            if not results:
                skipped += 1
                continue
            replacement = []
            for result in results:
                prefix = "[ERROR]" if result.status == "error" else "[CHECK]"
                detail = f"{prefix} Container {vmid} ({app}) / {result.component}: {result.detail}"
                if result.status == "update":
                    detail = f"{prefix} Container {vmid} ({app}) / {result.component}: update available {result.detail}"
                    available += 1
                elif result.status == "error":
                    errors.append(detail)
                elif result.status == "skipped":
                    skipped += 1
                replacement.append(detail)
            lines[index] = "\n".join(replacement)
        elif line.startswith("[DRY-RUN]") and "): up to date (" not in line:
            errors.append(line)
    summary = f"Available updates: {available}. Skipped: {skipped}. Errors: {len(errors)}."
    body = "\n".join(lines).rstrip()
    reported_lines = {line.strip() for line in body.splitlines()}
    details = [error for error in errors if error not in reported_lines]
    report = "\n".join(part for part in (body, summary, *details) if part)
    return report, errors


def scan(deadline):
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
            timeout = min(UPSTREAM_SCAN_TIMEOUT, deadline - monotonic())
            if timeout <= 0:
                return format_scan_report("", "Daily scan deadline reached before the upstream check")
            result = subprocess.run(
                ["/bin/bash", str(script)], env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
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
    extra_checks = check_skipped_applications(output, scan_error, deadline)
    return format_scan_report(output, scan_error, extra_checks=extra_checks)


def sync_notification_targets(execute=command):
    path = f"{NOTIFICATIONS_PATH}/matchers"
    matcher_path = f"{path}/{EVENT}"
    field = f"exact:type={EVENT}"
    for attempt in range(2):
        targets = json.loads(execute("pvesh", "get", f"{NOTIFICATIONS_PATH}/targets", "--output-format", "json"))
        enabled = sorted({target["name"] for target in targets if target.get("disable") in (None, False, "0")})
        matchers = json.loads(execute("pvesh", "get", path, "--output-format", "json"))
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
            execute("pvesh", *update)
        except subprocess.CalledProcessError:
            if attempt == 1:
                raise
            # Another node may have created the matcher or changed the available targets.
        else:
            return enabled


def submit_notifications(messages, execute, *, timeout):
    targets = sync_notification_targets(execute)
    if not targets:
        raise ValueError("No enabled Proxmox notification targets are configured")
    payload = json.dumps({"hostname": NODE, "messages": messages})
    execute("perl", "-MPVE::Notify", "-e", PERL_NOTIFY, input_text=payload, timeout=timeout)
    print(f"Proxmox notification targets: {', '.join(targets)}")


def notify(message):
    submit_notifications([message], command, timeout=90)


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


def send_report(report, deadline):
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
    if not parts:
        return
    if len(parts) > 1:
        parts = [f"LXC report ({index}/{len(parts)})\n{part}" for index, part in enumerate(parts, start=1)]

    def run_before_deadline(*args, input_text=None, timeout=20):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ValueError("Daily notification deadline reached before the report could be submitted")
        limit = remaining if timeout is None else min(timeout, remaining)
        return command(*args, input_text=input_text, timeout=limit)

    submit_notifications(parts, run_before_deadline, timeout=None)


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
        started = monotonic()
        with locked_state() as state:
            report, errors = scan(started + SCAN_TIMEOUT)
            print(report)
            if args.notify:
                send_report(report, started + DAILY_RUN_TIMEOUT)
        if errors:
            sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(f"Command {error.cmd[0]} failed: {error.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    except subprocess.TimeoutExpired as error:
        print(f"Command {error.cmd[0]} timed out after {error.timeout:g} seconds", file=sys.stderr)
        details = error.stderr or ""
        if isinstance(details, bytes):
            details = details.decode("utf-8", errors="replace")
        if details.strip():
            print(details.rstrip(), file=sys.stderr)
        sys.exit(1)
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)
