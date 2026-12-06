"""Check installed Jellyfin and Jellyfin FFmpeg packages."""

from .common import attempt
from .packages import check_packages


def check(run, _latest_release):
    return attempt("Jellyfin packages", check_packages, run, apt=(
        "jellyfin", "jellyfin-server", "jellyfin-web", "jellyfin-ffmpeg",
        "jellyfin-ffmpeg5", "jellyfin-ffmpeg6", "jellyfin-ffmpeg7", "jellyfin-ffmpeg8",
    ))
