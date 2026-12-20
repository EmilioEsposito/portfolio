"""Display the incoming Relay note in team history without copying its body into metadata."""

_PREFIX = "Incoming agent message from "
_BOUNDARY = " · untrusted content\n\n"


def relay_note(sender: str, text: str) -> str:
    return f"{_PREFIX}{sender}{_BOUNDARY}{text}"


def relay_preview(note: str) -> tuple[str, str]:
    """Only a display label. Approval uses the saved pair and message identifiers."""
    header, separator, body = note.partition(_BOUNDARY)
    if not separator or not header.startswith(_PREFIX):
        return "Sernia Relay", "Incoming agent message"
    sender = header.removeprefix(_PREFIX).rsplit(" (", 1)[0].strip()
    label = f"Sernia Relay · {sender}" if sender else "Sernia Relay"
    return label, " ".join(body.split())[:100] or "Incoming agent message"
