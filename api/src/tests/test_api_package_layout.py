"""Keep every package under api/src/ classified as Sernia operations or shared.

api/README.md lists the same classification.
"""

from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
TESTS_DIR = SRC / "tests"

SERNIA_OPERATIONS = frozenset(
    {
        "adhoc",
        "agent_conversations",
        "clickup",
        "contact",
        "google",
        "open_phone",
        "rental_listings",
        "sernia_ai",
        "sernia_knowledge",
        "sernia_mcp_host",
        "showing_bookings",
        "team_tasks",
        "zillow_leads",
    }
)
SHARED = frozenset(
    {
        "apscheduler_service",
        "cron",
        "database",
        "push",
        "schedulers",
        "user",
        "utils",
    }
)


def _has_source(directory: Path) -> bool:
    """A folder left behind with only bytecode is not a package."""
    return any(path.is_file() and "__pycache__" not in path.parts for path in directory.rglob("*"))


def _top_level_entries() -> set[str]:
    entries = set()
    for path in SRC.iterdir():
        if path.name.startswith(("_", ".")) or path == TESTS_DIR:
            continue
        if path.is_dir() and _has_source(path):
            entries.add(path.name)
        elif path.suffix == ".py":
            entries.add(path.stem)
    return entries


def test_every_package_under_api_src_is_classified():
    assert not SERNIA_OPERATIONS & SHARED
    classified = SERNIA_OPERATIONS | SHARED
    entries = _top_level_entries()
    assert entries - classified == set(), "Classify new packages here and in api/README.md"
    assert classified - entries == set(), "Remove packages that no longer exist"
