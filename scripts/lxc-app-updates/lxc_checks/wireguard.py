"""Check WireGuard packages and the optional WGDashboard installation."""

import re

from .common import attempt, released_version
from .packages import check_packages


READ_DASHBOARD_VERSION = r"""
if [ ! -f /etc/wgdashboard/src/wgd.sh ]; then
    exit 0
fi
for file in /etc/wgdashboard/src/modules/DashboardConfig.py /etc/wgdashboard/src/dashboard.py; do
    if [ -f "$file" ] && grep -im 1 -E '^[[:space:]]*dashboard_?version[[:space:]]*=' "$file"; then
        exit 0
    fi
done
printf 'version unavailable\n'
"""


def check_dashboard(run, latest_release):
    source_line = run("sh", "-c", READ_DASHBOARD_VERSION)
    if not source_line:
        return []
    version = re.fullmatch(r'''dashboard_?version\s*=\s*(['"])([^'"\s]+)\1\s*(?:#.*)?''', source_line, re.IGNORECASE)
    if not version:
        raise ValueError("unsupported WGDashboard version declaration")
    return [released_version("WGDashboard", version[2], latest_release("WGDashboard/WGDashboard"))]


def check(run, latest_release):
    yield from attempt("WireGuard packages", check_packages, run,
                       apt=("wireguard", "wireguard-tools"), apk=("wireguard-tools",))
    yield from attempt("WGDashboard", check_dashboard, run, latest_release)
