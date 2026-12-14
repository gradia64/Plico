"""tools/release_check.py: what release.yml checks on a tag before building.

A tag that does not match the version, or screenshots that point at a moving
branch, stay silent until a user installs the package, so they fail here.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import release_check as rc  # noqa: E402 -- tools/ is on the path only from here

PYPROJECT = '[project]\nname = "plico"\nversion = "1.2.3"\n'
SHOT = "https://raw.githubusercontent.com/gradia64/Plico/{0}/data/screenshots/main.png"
METAINFO = (
    "<component><screenshots><screenshot><image>"
    + SHOT.format("v1.2.3")
    + "</image></screenshot></screenshots><releases>"
    '<release version="1.2.3" date="2026-10-18"/>'
    '<release version="1.2.2" date="2026-10-01"/>'
    "</releases></component>"
)


def test_versions_agree():
    assert rc.check_versions("v1.2.3", PYPROJECT, METAINFO) == "1.2.3"


@pytest.mark.parametrize(
    ("tag", "pyproject", "metainfo"),
    [
        ("1.2.3", PYPROJECT, METAINFO),  # no "v"
        ("v1.2", PYPROJECT, METAINFO),
        ("v1.2.4", PYPROJECT, METAINFO),  # pyproject left behind
        ("v1.2.3", PYPROJECT.replace("1.2.3", "1.2.4"), METAINFO),
        ("v1.2.3", PYPROJECT, METAINFO.replace("1.2.3", "1.2.4")),  # release note forgotten
        ("v1.2.3", PYPROJECT, "<component/>"),
    ],
)
def test_versions_disagree(tag, pyproject, metainfo):
    with pytest.raises(rc.ReleaseError):
        rc.check_versions(tag, pyproject, metainfo)


def test_screenshots_pinned():
    rc.check_screenshots("v1.2.3", METAINFO)


def test_screenshots_on_main_refused():
    with pytest.raises(rc.ReleaseError, match="main.png"):
        rc.check_screenshots("v1.2.3", METAINFO.replace("v1.2.3/", "main/"))


def test_screenshots_in_the_old_folder_refused():
    """Until 0.2.3 they were in flatpak/screenshots, which later tags lack."""
    with pytest.raises(rc.ReleaseError, match="main.png"):
        rc.check_screenshots("v1.2.3", METAINFO.replace("/data/", "/flatpak/"))


def test_the_metainfo_is_where_the_check_reads_it():
    assert (ROOT / rc.METAINFO).is_file()
