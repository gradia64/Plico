"""Checks a release tag must pass before release.yml builds anything from it.

- the tag is ``v`` + the version in ``pyproject.toml`` and the newest
  ``<release>`` of the AppStream metainfo, all three the same;
- the screenshots in the metainfo point at the tag, under ``data/screenshots``:
  software centres fetch them from that URL long after the release, and
  ``main`` keeps moving.

The signature of the tag is checked apart, by ``scripts/verify-tag.sh``.
"""

import re
import tomllib
import xml.etree.ElementTree as ET

APP_ID = "io.github.gradia64.plico"
METAINFO = f"data/{APP_ID}.metainfo.xml"
SCREENSHOTS = "data/screenshots/"


class ReleaseError(Exception):
    """The tag is not something that can be shipped as it is."""


def check_versions(tag: str, pyproject: str, metainfo: str) -> str:
    """The version *tag* releases, if the three places agree on it."""
    match = re.fullmatch(r"v(\d+\.\d+\.\d+)", tag)
    if match is None:
        raise ReleaseError(f"il tag {tag!r} non è nella forma vX.Y.Z")
    version = match.group(1)
    declared = tomllib.loads(pyproject)["project"]["version"]
    if declared != version:
        raise ReleaseError(f"pyproject.toml dice {declared}, il tag {version}")
    # The newest release comes first: that is the order AppStream requires.
    release = ET.fromstring(metainfo).find("releases/release")
    if release is None or release.get("version") != version:
        found = None if release is None else release.get("version")
        raise ReleaseError(f"l'ultima <release> della metainfo è {found}, il tag {version}")
    return version


def check_screenshots(tag: str, metainfo: str) -> None:
    """Every screenshot is a file of *tag*, under ``data/screenshots``."""
    images = [i.text or "" for i in ET.fromstring(metainfo).iter("image")]
    unpinned = [url for url in images if f"/{tag}/{SCREENSHOTS}" not in url]
    if unpinned:
        raise ReleaseError(
            f"screenshot non in {tag}/{SCREENSHOTS} nella metainfo: " + ", ".join(unpinned)
        )
