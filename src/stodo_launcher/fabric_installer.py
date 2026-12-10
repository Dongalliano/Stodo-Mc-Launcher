import re
from pathlib import Path

from portablemc import fabric as portablemc_fabric


_RECOMMENDED_VERSION_RE = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9.+_-]*):([A-Za-z0-9][A-Za-z0-9.+_-]*)"
)


def parse_recommended_fabric_version(value):
    if not isinstance(value, str):
        raise ValueError("Die empfohlene Fabric-Version fehlt in server.json.")
    match = _RECOMMENDED_VERSION_RE.fullmatch(value)
    if match is None:
        raise ValueError("Die empfohlene Fabric-Version in server.json ist ungültig.")
    return match.group(1), match.group(2)


def fabric_profile_id(minecraft_version, loader_version):
    return f"fabric-{minecraft_version}-{loader_version}"


def recommended_fabric_profile_ids(minecraft_version, loader_version):
    return (
        fabric_profile_id(minecraft_version, loader_version),
        f"fabric-loader-{loader_version}-{minecraft_version}",
    )


def is_fabric_profile_id(version_id):
    return version_id.startswith("fabric-")


def find_recommended_fabric_profile(game_dir, minecraft_version, loader_version):
    for version_id in recommended_fabric_profile_ids(
        minecraft_version, loader_version,
    ):
        version_json = game_dir / "versions" / version_id / f"{version_id}.json"
        if version_json.is_file():
            return version_id
    return None


def install_recommended_fabric(
    game_dir: Path,
    minecraft_version: str,
    loader_version: str,
    handler: portablemc_fabric.Handler | None = None,
) -> tuple[str, bool]:
    existing_profile = find_recommended_fabric_profile(
        game_dir, minecraft_version, loader_version,
    )
    if existing_profile is not None:
        return existing_profile, False

    version_id = fabric_profile_id(minecraft_version, loader_version)
    version_json = game_dir / "versions" / version_id / f"{version_id}.json"
    installer = portablemc_fabric.Installer(
        portablemc_fabric.Loader.Fabric,
        minecraft_version,
        loader_version,
    )
    installer.set_main_dir(game_dir)
    installer.install(handler)

    if not version_json.is_file():
        raise RuntimeError("PortableMC hat das Fabric-Profil nicht erstellt.")
    return version_id, True
