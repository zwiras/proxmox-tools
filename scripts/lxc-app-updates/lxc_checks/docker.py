"""Check Docker Engine, Compose and images running inside a Docker LXC."""

from .common import attempt
from .docker_images import check_images
from .packages import check_packages


def check(run, _latest_release):
    yield from attempt("Docker packages", check_packages, run,
                       apt=("docker-ce", "docker-ce-cli", "docker.io", "docker-compose", "docker-compose-v2",
                            "docker-compose-plugin", "docker-buildx", "docker-buildx-plugin", "containerd.io"),
                       apk=("docker", "docker-cli", "docker-cli-compose", "docker-cli-buildx", "containerd"))
    yield from attempt("Docker images", check_images, run)
