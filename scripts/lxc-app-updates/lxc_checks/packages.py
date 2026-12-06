"""Check packages with the repositories and solver inside the target LXC."""

import re
from subprocess import CalledProcessError

from .common import Result


APT_CHANGE = re.compile(r"^Inst (\S+) \[(\S+)] \((\S+)", re.MULTILINE)
APK_UPGRADE = re.compile(r"^\(\s*\d+/\d+\) Upgrading ([^@\s]+)(?:@\S+)? \((\S+) -> (\S+)\)", re.MULTILINE)


def check_packages(run, *, apt=(), apk=(), apt_only_upgrade=False):
    system = re.search(r"^ID=['\"]?([\w-]+)", run("cat", "/etc/os-release"), re.MULTILINE)
    if system and system[1] == "alpine" and apk:
        return check_apk(run, apk)
    if system and system[1] in ("debian", "ubuntu") and apt:
        return check_apt(run, apt, only_upgrade=apt_only_upgrade)
    return [Result("Packages", "skipped", "no package check for this distribution")]


def check_apt(run, packages, *, only_upgrade=False):
    inventory = run("dpkg-query", "-W", "-f=${db:Status-Status}\t${Package}\t${Version}\n")
    installed = {}
    for line in inventory.splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[0] == "installed" and fields[1] in packages:
            installed[fields[1]] = fields[2]
    if not installed:
        return [Result("APT packages", "skipped", "none of the expected packages are installed")]
    run("apt-get", "-o", "APT::Update::Error-Mode=any", "-o", "Acquire::Retries=0", "update", timeout=60)
    if only_upgrade:
        simulation = run("apt", "-s", "install", "--only-upgrade", *installed, timeout=30)
    else:
        simulation = run("apt-get", "-s", "--with-new-pkgs", "upgrade", timeout=30)
    upgrades = {}
    for name, old, new in APT_CHANGE.findall(simulation):
        package = name.split(":", 1)[0]
        if installed.get(package) != old:
            continue
        try:
            run("dpkg", "--compare-versions", new, "gt", old)
        except CalledProcessError as error:
            if error.returncode != 1:
                raise
        else:
            upgrades[package] = new
    return package_results(installed, upgrades)


def check_apk(run, packages):
    inventory = run("apk", "list", "--installed", *packages)
    installed = {}
    for name in packages:
        match = re.search(rf"^{re.escape(name)}-([0-9][^\s]*)(?=[ \t]|$)", inventory, re.MULTILINE)
        if match:
            installed[name] = match[1]
    if not installed:
        return [Result("APK packages", "skipped", "none of the expected packages are installed")]
    run("apk", "update", timeout=60)
    simulation = run("apk", "upgrade", "--simulate", timeout=30)
    upgrades = {name: new for name, old, new in APK_UPGRADE.findall(simulation) if installed.get(name) == old}
    return package_results(installed, upgrades)


def package_results(installed, upgrades):
    results = []
    for name, version in sorted(installed.items()):
        if name in upgrades:
            results.append(Result(name, "update", f"{version} → {upgrades[name]}"))
        else:
            results.append(Result(name, "current", f"no upgrade planned ({version})"))
    return results
