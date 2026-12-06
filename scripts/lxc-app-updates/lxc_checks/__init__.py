"""Application checks for Community Scripts that lack release detection."""

from . import adguard, docker, jellyfin, npmplus, openproject, wireguard


CHECKS = {
    "adguard": adguard.check,
    "alpine-adguard": adguard.check,
    "docker": docker.check,
    "jellyfin": jellyfin.check,
    "npmplus": npmplus.check,
    "openproject": openproject.check,
    "wireguard": wireguard.check,
}
