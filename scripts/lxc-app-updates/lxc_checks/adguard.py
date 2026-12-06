"""Check the standalone AdGuard Home binary against its stable release."""

import re

from .common import attempt, released_version


def check_version(run, latest_release):
    output = run("/opt/AdGuardHome/AdGuardHome", "--version")
    version = re.search(r"\bversion\s+([^\s,]+)", output, re.IGNORECASE)
    if not version:
        raise ValueError("unsupported AdGuard Home version output")
    return [released_version("AdGuard Home", version[1], latest_release("AdguardTeam/AdGuardHome"))]


def check(run, latest_release):
    return attempt("AdGuard Home", check_version, run, latest_release)
