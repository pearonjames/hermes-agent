"""Fail-closed inventory for explicit whole-folder reading requests.

A filesystem inventory proves coverage of a concrete snapshot, not comprehension.
The model must still use what it read. Never infer a complete read from a write.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from tools.file_tools_read_tracking import _READ_TIMESTAMPS_CAP, has_complete_read

_FULL_REQUEST = re.compile(
    r"\b(?:read|scan|review|look\s+(?:at|through))\b.{0,110}\b(?:all|every)\b.{0,50}\b(?:files?|documents?)\b"
    r"|\b(?:all|every)\b.{0,25}\b(?:files?|documents?)\b.{0,90}\b(?:read|scan|review)\b",
    re.IGNORECASE | re.DOTALL,
)


_SCOPED_REQUEST = re.compile(
    r"\b(?:read|scan|review|look\s+(?:at|through))\b[^.;!?\n]{0,110}"
    r"(?:\b(?:all|every)\b(?:\s+\w+){0,4}\s+\b(?:files?|documents?)\b"
    r"[^.;!?\n]{0,70}\b(?:in|under|of|from)\s+"
    r"\b(?:this|current)\s+(?:(?:project|repo(?:sitory)?|workspace)\s+)?"
    r"(?:folder|directory|project|repo(?:sitory)?|workspace)\b"
    r"|\b(?:this|current)\s+(?:(?:project|repo(?:sitory)?|workspace)\s+)?"
    r"(?:folder|directory|project|repo(?:sitory)?|workspace)\b"
    r"[^.;!?\n]{0,70}\b(?:all|every)\b(?:\s+\w+){0,4}\s+\b(?:files?|documents?)\b)",
    re.IGNORECASE,
)

_SCOPED_EVERYTHING = re.compile(
    r"\b(?:read|scan|review)\s+(?:everything|all\s+of\s+it|it\s+all)\s+"
    r"(?:in|under|from)\s+(?:this|current)\s+"
    r"(?:(?:project|repo(?:sitory)?|workspace)\s+)?"
    r"(?:folder|directory|project|repo(?:sitory)?|workspace)\b",
    re.IGNORECASE,
)

_AFFIRMATIVE_OPENING = re.compile(
    r"^\s*(?:please\s+|(?:can|could)\s+you\s+(?:please\s+)?|"
    r"i\s+(?:want|would\s+like)\s+you\s+to\s+|i'd\s+like\s+you\s+to\s+)?"
    r"(?P<action>read|scan|review|look\s+(?:at|through))\b",
    re.IGNORECASE,
)

_RETRACTED_REQUEST = re.compile(
    r"\b(?:actually\s+(?:don't|do\s+not|never)|wait|scratch\s+that|never\s*mind)\b",
    re.IGNORECASE,
)

@dataclass
class FullReadAudit:
    root: Path
    files: tuple[Path, ...]
    inventory_error: str | None = None
    delivery_callbacks: tuple | None = None

    @classmethod
    def start(cls, user_text: str, root: Path) -> FullReadAudit | None:
        """Snapshot the filesystem before synthesis (including hidden subfolders)."""
        if not isinstance(user_text, str) or not (
            _FULL_REQUEST.search(user_text) or _SCOPED_EVERYTHING.search(user_text)
        ):
            return None
        root = Path(root).resolve(strict=True)
        if root.is_file():
            files = (root,)
        else:
            # Stop before a huge tree becomes an impossible audit: the read
            # tracker retains at most this many completed file versions.
            found = []
            for path in root.rglob("*"):
                if path.is_symlink():
                    return cls(
                        root=root, files=(),
                        inventory_error=(
                            f"Full-read audit cannot follow symlink {path}; "
                            "its target may be outside the requested folder."
                        ),
                    )
                if path.is_file():
                    found.append(path.resolve())
                    if len(found) > _READ_TIMESTAMPS_CAP:
                        return cls(
                            root=root, files=(),
                            inventory_error=(
                                f"Full-read audit cannot verify more than {_READ_TIMESTAMPS_CAP} "
                                "files in one turn. No complete-read claim was made."
                            ),
                        )
            files = tuple(sorted(found))
        # Modification time cannot establish when a file was copied into this
        # folder. Even a time-qualified request needs the complete inventory;
        # the agent can identify the new subset after reading it.
        return cls(root=root, files=files)

    def missing(self, task_id: str) -> list[Path]:
        """Check actual reads, including stable versions and all paginated lines."""
        if self.inventory_error:
            raise RuntimeError(self.inventory_error)
        return [p for p in self.files if not has_complete_read(str(p), task_id)]

    def restore_delivery(self, agent) -> None:
        """Restore stream callbacks on every turn exit, including errors/interrupts."""
        if self.delivery_callbacks is not None:
            (agent.stream_delta_callback, agent.interim_assistant_callback,
             agent._stream_callback) = self.delivery_callbacks
            self.delivery_callbacks = None

    def incomplete_notice(self, task_id: str) -> str:
        missing = self.missing(task_id)
        shown = "\n".join(f"- {p}" for p in missing[:40])
        remainder = f"\n- … {len(missing) - 40} more" if len(missing) > 40 else ""
        return (
            f"Read incomplete: {len(missing)} of {len(self.files)} inventoried files have "
            f"not been read in full. No summary or analysis was delivered.\n{shown}{remainder}"
        )


def install_for_turn(agent, user_text: str, root: Path) -> None:
    """Arm the coverage guard and hold back all live assistant text until it passes."""
    agent._full_read_audit = None
    agent._full_read_audit_nudges = 0
    if not isinstance(user_text, str):
        return
    opening = _AFFIRMATIVE_OPENING.match(user_text)
    scoped = _SCOPED_REQUEST.search(user_text) or _SCOPED_EVERYTHING.search(user_text)
    if (opening is None or scoped is None
            or scoped.start() != opening.start("action")
            or _RETRACTED_REQUEST.search(user_text[scoped.end():])):
        return
    try:
        audit = FullReadAudit.start(user_text, root)
    except Exception as exc:
        audit = FullReadAudit(root=Path(root), files=(), inventory_error=str(exc))
    agent._full_read_audit = audit
    if audit is not None:
        audit.delivery_callbacks = (
            getattr(agent, "stream_delta_callback", None),
            getattr(agent, "interim_assistant_callback", None),
            getattr(agent, "_stream_callback", None),
        )
        agent.stream_delta_callback = None
        agent.interim_assistant_callback = None
        agent._stream_callback = None
