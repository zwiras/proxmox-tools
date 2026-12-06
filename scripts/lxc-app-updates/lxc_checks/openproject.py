"""Check the OpenProject version offered by the LXC's APT repositories."""

from .common import attempt
from .packages import check_packages


def check(run, _latest_release):
    return attempt("OpenProject packages", check_packages, run, apt=("openproject",), apt_only_upgrade=True)
