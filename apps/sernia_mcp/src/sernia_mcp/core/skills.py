"""Read playbook metadata for the hosted catalog and local skill fixtures.

The standalone development harness uses files under WORKSPACE_PATH. The
production host supplies the Markdown from reviewed Postgres revisions.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sernia_mcp import config
from sernia_mcp.core.errors import NotFoundError, ValidationError


@dataclass(frozen=True)
class SkillMeta:
    """Lightweight metadata about a skill — name, URI, description."""

    name: str
    uri: str
    description: str


def playbook_parts(text: str) -> tuple[str, str]:
    """Read a one-line catalog summary and the separately loaded instructions.

    Support the original skill manifest and plain Markdown from Team Knowledge.
    Never use a paragraph of instructions as the catalog description.
    """
    text = text.replace("\r\n", "\n")
    body = text
    description = ""
    if text.startswith("---\n"):
        front, marker, rest = (text[4:] + "\n").partition("\n---\n")
        if marker:
            body = rest.strip()
            for line in front.splitlines():
                line = line.strip()
                if line.startswith("description:"):
                    value = line.removeprefix("description:").strip()
                    if value not in {"|", ">", "|-", ">-", "|+", ">+"}:
                        description = value.strip("\"'")
                    break
    first = body.lstrip().partition("\n")[0]
    if not description and first.startswith("# "):
        description = first[2:].strip()
    return description[:1024], body


MEMORY_URI = "memory://current"


def _resource_path(root: Path, *parts: str) -> Path:
    """A repository link must never redirect a resource to a different file."""
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValidationError("Knowledge resources cannot be symbolic links.")
    return path


def list_skills() -> list[SkillMeta]:
    """Return metadata for every skill under ``<WORKSPACE_PATH>/.claude/skills/``.

    Each subdirectory containing a readable ``SKILL.md`` becomes one entry.
    Sorted by name for stable output.
    """
    skills_dir = _resource_path(config.WORKSPACE_PATH, ".claude", "skills")
    if not skills_dir.is_dir():
        return []

    skills: list[SkillMeta] = []
    for entry in sorted(skills_dir.iterdir()):
        if entry.is_symlink():
            continue
        skill_md = entry / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            continue
        try:
            text = skill_md.read_text(encoding="utf-8")
        except OSError:
            continue
        skills.append(
            SkillMeta(
                name=entry.name,
                uri=f"skill://{entry.name}/SKILL.md",
                description=playbook_parts(text)[0],
            )
        )
    return skills


def _validate_skill_name(name: str) -> None:
    """Reject anything that isn't a plain skill name."""
    if not name or "/" in name or "\\" in name or ".." in name or name.startswith("."):
        raise ValidationError(f"invalid skill name: {name!r}")


def read_skill(name: str, *, root: Path | None = None) -> str:
    """Read full ``SKILL.md`` content for a named skill."""
    _validate_skill_name(name)
    skill_md = _resource_path(root or config.WORKSPACE_PATH, ".claude", "skills", name, "SKILL.md")
    if not skill_md.is_file():
        raise NotFoundError(f"skill not found: {name}")
    return skill_md.read_text(encoding="utf-8")


def write_skill(name: str, content: str) -> Path:
    """Overwrite ``SKILL.md`` for a skill, creating the directory if needed."""
    _validate_skill_name(name)
    skill_md = _resource_path(config.WORKSPACE_PATH, ".claude", "skills", name, "SKILL.md")
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    skill_md.write_text(content, encoding="utf-8")
    return skill_md


def read_memory(*, root: Path | None = None) -> str:
    """Read ``MEMORY.md`` content, or empty string if it doesn't exist yet."""
    memory_md = _resource_path(root or config.WORKSPACE_PATH, "MEMORY.md")
    if not memory_md.is_file():
        return ""
    return memory_md.read_text(encoding="utf-8")


def write_memory(content: str) -> Path:
    """Overwrite ``MEMORY.md``, creating ``WORKSPACE_PATH`` if needed."""
    config.WORKSPACE_PATH.mkdir(parents=True, exist_ok=True)
    memory_md = _resource_path(config.WORKSPACE_PATH, "MEMORY.md")
    memory_md.write_text(content, encoding="utf-8")
    return memory_md


def resolve_uri(uri: str) -> tuple[str, str | None]:
    """Map a Sernia URI to ``(kind, skill_name)``.

    Returns ``("memory", None)`` for ``memory://current`` or
    ``("skill", name)`` for ``skill://<name>/SKILL.md``. Raises ``ValidationError``
    for anything else.
    """
    if uri == MEMORY_URI:
        return ("memory", None)

    if uri.startswith("skill://"):
        suffix = uri.removeprefix("skill://")
        if not suffix.endswith("/SKILL.md"):
            raise ValidationError(f"skill URI must end with /SKILL.md, got {uri!r}")
        name = suffix[: -len("/SKILL.md")]
        return ("skill", name)

    raise ValidationError(
        f"unsupported URI {uri!r}. Use 'memory://current' or 'skill://<name>/SKILL.md'."
    )


@dataclass(frozen=True)
class Knowledge:
    """Read only the two published URI families in the caller's checkout."""

    root: Path

    async def read_resource(self, uri: str) -> str:
        """Return memory or one skill. Never accept a filesystem path."""
        # Like edits, read these small local files without yielding halfway
        # through another connector call's read/modify/write.
        return self.text(uri)

    def text(self, uri: str) -> str:
        """Synchronous read for a read-modify-write in the same event loop turn."""
        kind, name = resolve_uri(uri)
        if kind == "memory":
            return read_memory(root=self.root)
        assert name is not None
        return read_skill(name, root=self.root)
