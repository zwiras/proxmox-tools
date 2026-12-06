"""Check the image selected by the Community Scripts NPMplus Compose project."""

import json

from .common import attempt
from .docker_images import check_images
from .packages import check_packages


COMPOSE = ("sh", "-c", 'cd /opt && exec docker compose "$@"', "docker-compose")


def check_compose_image(run):
    project = json.loads(run(*COMPOSE, "config", "--format", "json", "npmplus"))
    image = project["services"]["npmplus"]["image"]
    if not isinstance(image, str) or not image:
        raise ValueError("could not resolve the NPMplus image from Compose")
    container_ids = run(*COMPOSE, "ps", "--status", "running", "--quiet", "npmplus").split()
    return check_images(run, container_ids=container_ids, reference=image, component="NPMplus image")


def check(run, _latest_release):
    yield from attempt("NPMplus Docker packages", check_packages, run, apk=("docker", "docker-cli-compose"))
    yield from attempt("NPMplus image", check_compose_image, run)
