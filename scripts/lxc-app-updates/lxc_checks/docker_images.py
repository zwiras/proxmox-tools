"""Compare a running Docker image with registry metadata without pulling layers."""

import json
import re

from .common import Result, attempt


DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
CONTAINER_FIELDS = '{{.Name}}\t{{.Config.Image}}\t{{.Image}}\t{{json (index . "ImageManifestDescriptor")}}'
DEFAULT_VARIANTS = {"amd64": "v1", "arm64": "v8"}
# Docker stores unpublished manifest lists alongside its CLI configuration.
# Keep registry credentials available while giving the manifest command an empty cache.
REGISTRY_INSPECT = """
set -eu
config=${DOCKER_CONFIG:-"$HOME/.docker"}
case "$config" in
    /*) ;;
    *) config="$PWD/$config" ;;
esac
isolated=$(mktemp -d)
trap 'rm -f -- "$isolated/config.json"; rmdir -- "$isolated"' EXIT
if [ -f "$config/config.json" ]; then
    ln -s -- "$config/config.json" "$isolated/config.json"
fi
docker --config "$isolated" --context default manifest inspect "$@"
"""


def check_images(run, *, container_ids=None, reference=None, component="Docker images"):
    if container_ids is None:
        container_ids = run("docker", "ps", "--quiet").split()
    if not container_ids:
        yield Result(component, "skipped", "no matching running containers")
        return
    driver_status = json.loads(run("docker", "info", "--format", "{{json .DriverStatus}}")) or ()
    containerd = dict(driver_status).get("driver-type") == "io.containerd.snapshotter.v1"
    for container_id in container_ids:
        yield from attempt(f"Docker container {container_id}", check_image, run, container_id, reference,
                           containerd=containerd)


def platform_key(operating_system, architecture, variant):
    if variant in ("", None, "<no value>"):
        variant = DEFAULT_VARIANTS.get(architecture, "")
    return operating_system, architecture, variant


def descriptor_platform(descriptor):
    platform = descriptor.get("platform") or {}
    return platform_key(platform.get("os"), platform.get("architecture"), platform.get("variant"))


def check_image(run, container_id, expected_reference, *, containerd):
    details = run("docker", "container", "inspect", "--format", CONTAINER_FIELDS, container_id)
    name, reference, image_id, local_manifest = details.split("\t")
    name = name.lstrip("/")
    reference = expected_reference or reference
    if "@" in reference or DIGEST.fullmatch(reference) or re.fullmatch(r"[a-f0-9]{64}", reference):
        return [Result(name, "skipped", "image is pinned to a digest or local ID")]

    local_descriptor = json.loads(local_manifest) or {}
    local_digest = local_descriptor.get("digest")
    if containerd and not local_digest:
        return [Result(name, "skipped", "Docker did not expose the running image manifest")]

    platform = descriptor_platform(local_descriptor)
    if not all(platform[:2]):
        local_platform = run(
            "docker", "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}/{{.Variant}}", image_id,
        )
        platform = platform_key(*local_platform.split("/"))

    registry = json.loads(run("sh", "-c", REGISTRY_INSPECT, "docker-manifest", "--verbose", "--", reference))
    manifests = registry if isinstance(registry, list) else [registry]
    matches = [entry for entry in manifests if descriptor_platform(entry["Descriptor"]) == platform]
    if len(matches) != 1:
        return [Result(name, "error", f"no unique registry manifest for {'/'.join(filter(None, platform))}")]

    if local_digest:
        registry_digest = matches[0]["Descriptor"]["digest"]
    else:
        local_digest = image_id
        manifest = matches[0].get("OCIManifest") or matches[0].get("SchemaV2Manifest")
        if not manifest:
            repository, slash, image = reference.rpartition("/")
            target = f"{repository}{slash}{image.split(':', 1)[0]}@{matches[0]['Descriptor']['digest']}"
            manifest = json.loads(run("sh", "-c", REGISTRY_INSPECT, "docker-manifest", "--", target))
        registry_digest = manifest["config"]["digest"]

    if not DIGEST.fullmatch(registry_digest) or not DIGEST.fullmatch(local_digest):
        raise ValueError("unexpected image digest")
    if registry_digest == local_digest:
        return [Result(name, "current", f"running image matches {reference}")]
    return [Result(name, "update", f"image {reference}: {local_digest[7:19]} → {registry_digest[7:19]}")]
