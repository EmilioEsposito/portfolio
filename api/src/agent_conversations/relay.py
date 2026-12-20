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


def add_relay_preview(pending: list[dict], targets: dict, messages: list[dict]) -> None:
    """Show saved delivery rules on pending cards without exposing the grant or changing tool args."""
    inputs = {}
    for call in pending:
        key = call["tool_call_id"]
        preview = targets.get(key, {}).get("preview")
        if call["tool_name"] == "agent_share" and preview:
            call["args"] = inputs[key] = {
                **call["args"],
                "relay_delivery": preview["relay_delivery"],
                "relay_review": preview["relay_review"],
                "board_id": targets[key].get("board_id"),
            }
    if inputs:
        for message in messages:
            for part in message["parts"]:
                key = part.get("toolCallId")
                if part.get("state") == "input-available" and key in inputs:
                    part["input"] = inputs[key]
