"""Result and version helpers shared by application checks."""

from dataclasses import dataclass
import re
from subprocess import CalledProcessError, TimeoutExpired


VERSION = re.compile(r"(?:release/)?[vV]?(\d{1,12}(?:\.\d{1,12}){1,3})(?:\+[A-Za-z0-9.-]{1,60})?", re.ASCII)


@dataclass(frozen=True)
class Result:
    component: str
    status: str
    detail: str


def version_key(value):
    match = VERSION.fullmatch(value)
    if not match:
        raise ValueError("expected a version number such as 1.2.3")
    parts = tuple(map(int, match[1].split(".")))
    return parts + (0,) * (4 - len(parts))


def released_version(component, installed, latest):
    local_version = version_key(installed)
    release_version = version_key(latest)
    if release_version > local_version:
        return Result(component, "update", f"{installed} → {latest}")
    if release_version < local_version:
        return Result(component, "current", f"{installed} is newer than release {latest}")
    return Result(component, "current", f"up to date ({installed})")


def attempt(component, check, *args, **kwargs):
    try:
        yield from check(*args, **kwargs)
        return
    except CalledProcessError as error:
        step = " ".join(error.cmd[6:8]) if error.cmd[0] == "pct" else error.cmd[0]
        detail = f"{step} failed (exit {error.returncode})"
    except TimeoutExpired:
        detail = "check timed out"
    except OSError:
        detail = "could not reach the container or update source"
    except (ValueError, KeyError, TypeError, IndexError):
        detail = "could not read the installed or available version"
    yield Result(component, "error", detail)
