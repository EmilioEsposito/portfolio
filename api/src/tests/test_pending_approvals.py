"""The pending-approvals list (GET /workflow/pending) against real rows.

It finds what waits for approval in the database, by the chat's own rule: a
tool call in the conversation's last model response that no later request
returns.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from sqlalchemy import delete

from api.src.agent_conversations import models
from api.src.agent_conversations.models import (
    AgentConversation,
    get_conversation_with_pending,
    list_pending_conversations,
    save_agent_conversation,
)
from api.src.database.database import AsyncSessionFactory

ASK = ModelRequest(parts=[UserPromptPart("Synthetic request")])


def call(tool_call_id: str, args: dict | str = "{}") -> ToolCallPart:
    return ToolCallPart("send_external_sms", args, tool_call_id=tool_call_id)


def answer(tool_call_id: str) -> ModelRequest:
    return ModelRequest(
        parts=[ToolReturnPart("send_external_sms", "sent", tool_call_id=tool_call_id)]
    )


@pytest_asyncio.fixture
async def agent():
    """A one-off agent name, so the list reads only this test's rows."""
    name = f"pending-test-{uuid4()}"
    yield name
    async with AsyncSessionFactory() as session:
        await session.execute(delete(AgentConversation).where(AgentConversation.agent_name == name))
        await session.commit()


async def save(agent: str, cid: str, messages: list, metadata: dict | None = None) -> None:
    async with AsyncSessionFactory() as session:
        await save_agent_conversation(session, cid, agent, messages, metadata=metadata)
        await session.commit()


@pytest.mark.asyncio
async def test_lists_only_calls_waiting_in_the_last_response(agent):
    waiting = [
        ASK,
        ModelResponse(parts=[TextPart("Drafted."), call("a1", {"message": "Hi"}), call("a2")]),
    ]
    # Some calls answered, one still waiting: only that one is listed.
    partly = [
        ASK,
        ModelResponse(parts=[call("b1"), call("b2", '{"message": "Bye"}')]),
        answer("b1"),
    ]
    answered = [
        ASK,
        ModelResponse(parts=[call("c1")]),
        answer("c1"),
        ModelResponse(parts=[TextPart("Sent.")]),
    ]
    # An unanswered call further back was interrupted; the chat repairs it.
    interrupted = [
        ASK,
        ModelResponse(parts=[call("d1")]),
        ASK,
        ModelResponse(parts=[TextPart("Done.")]),
    ]
    running = [ASK, ModelResponse(parts=[call("e1")])]
    await save(agent, "waiting", waiting)
    await save(agent, "partly", partly)
    await save(agent, "answered", answered)
    await save(agent, "interrupted", interrupted)
    await save(agent, "running", running, {"web_chat_run": {"id": "r", "status": "running"}})
    failed_reads = [
        ToolCallPart("clickup_get_tasks", {"task_id": task_id}, tool_call_id=task_id)
        for task_id in ("t1", "t2")
    ]
    await save(
        agent,
        "failed-check",
        [ASK, ModelResponse(parts=failed_reads), ModelRequest(parts=[])],
        {"trigger_source": "scheduled_check", "partial": True, "error": True},
    )
    await save(agent, "empty", [])

    listed = {item["conversation_id"]: item for item in await list_pending_conversations(agent)}

    assert set(listed) == {"waiting", "partly"}
    assert all(item["has_pending"] for item in listed.values())
    assert [(p["tool_call_id"], p["args"]) for p in listed["waiting"]["pending"]] == [
        ("a1", {"message": "Hi"}),
        ("a2", {}),
    ]
    assert listed["partly"]["pending"] == [
        {"tool_call_id": "b2", "tool_name": "send_external_sms", "args": {"message": "Bye"}}
    ]
    # The same answer the chat's approval card gets for each conversation.
    for cid in ("waiting", "partly", "answered", "interrupted", "failed-check"):
        chat = await get_conversation_with_pending(cid)
        assert [p["tool_call_id"] for p in chat["pending"]] == [
            p["tool_call_id"] for p in listed.get(cid, {}).get("pending", [])
        ], cid


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["web_approval_claim", "sms_approval"])
async def test_a_submitted_decision_is_not_listed_as_waiting(agent, key):
    """Its calls stay unanswered in the history until the resumed run is saved."""
    history = [ASK, ModelResponse(parts=[call("a1")])]

    def claim(minutes: int) -> dict:
        expires = datetime.now(UTC) + timedelta(minutes=minutes)
        return {key: {"call_ids": ["a1"], "claimed": True, "expires_at": expires.isoformat()}}

    await save(agent, "carried-out", history, claim(10))
    # It stopped before the result was saved: a person still has to close it.
    await save(agent, "stopped", history, claim(-1))
    await save(agent, "waiting", history, {key: {"call_ids": ["a1"]}})

    listed = {item["conversation_id"] for item in await list_pending_conversations(agent)}

    assert listed == {"stopped", "waiting"}
    assert (await get_conversation_with_pending("carried-out"))["pending"] == []
    assert len((await get_conversation_with_pending("stopped"))["pending"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    [r'{"message": "Unit \q is ready"}', '{"message": "Your tour is'],
    ids=["invalid escape", "cut off"],
)
async def test_arguments_that_are_not_json_show_as_stored(agent, stored, monkeypatch):
    warn = Mock()
    monkeypatch.setattr(models.logfire, "warn", warn)
    cid = f"unreadable-{uuid4()}"
    # Between two conversations that can be read, which are listed as ever.
    await save(agent, f"{cid}-before", [ASK, ModelResponse(parts=[call("v1", '{"a": 0}')])])
    await save(agent, cid, [ASK, ModelResponse(parts=[call("u1", stored), call("u2", '{"a": 1}')])])
    await save(agent, f"{cid}-after", [ASK, ModelResponse(parts=[call("v2", {"a": 2})])])

    listed = {
        item["conversation_id"]: item["pending"] for item in await list_pending_conversations(agent)
    }

    assert {key: [p["args"] for p in pending] for key, pending in listed.items()} == {
        f"{cid}-before": [{"a": 0}],
        cid: [stored, {"a": 1}],
        f"{cid}-after": [{"a": 2}],
    }
    # The log names the call and the error, and nothing of what the call says.
    warn.assert_called_once_with(
        "stored tool call arguments are not valid JSON",
        error_type="JSONDecodeError",
        conversation_id=cid,
        tool_call_id="u1",
        tool_name="send_external_sms",
    )
    chat = await get_conversation_with_pending(cid)
    assert chat["pending"] == listed[cid]


# A lead run as the lead agent saves it: its first message is the case prompt,
# so the list names the lead, the unit and the email instead. Invented lead.
FORM = "Zillow form details (not written by the lead):"
INQUIRY = "Casey is requesting information about 12 Example St #3, Pittsburgh, PA, 15224"


def lead_metadata(messages: list[dict], **outcome_lead: str) -> dict:
    return {
        "handler": "zillow_lead_agent",
        "trigger_source": "zillow_email_event",
        "lead_thread_id": "1a2b3c4d5e6f7a8b",
        "subjects": [f"Re: {INQUIRY}"],
        "outcome": {"action": "reply", "lead": outcome_lead},
        "case": {
            "thread": {"messages": messages},
            "listings": [
                {"unit": "12-3", "address": "12 Example St Apt 3, Pittsburgh, PA 15224"},
                {"unit": "40-1", "address": "40 Sample Ave Apt 1, Pittsburgh, PA 15206"},
            ],
        },
    }


FIRST = {
    "from_sernia": False,
    "subject": INQUIRY,
    "body": f"I would like to schedule a tour.\n\n{FORM}\n- Name: Casey Lee\n- Pets: No",
}
OURS = {"from_sernia": True, "subject": f"Re: {INQUIRY}", "body": "Hi Casey, here are times."}
SECOND = {
    "from_sernia": False,
    "subject": f"Re: {INQUIRY}",
    "body": f"Does   Saturday\nwork?\n\n{FORM}\n- Listing: 12 Example St #3, Pittsburgh, PA 15224",
}


@pytest.mark.asyncio
async def test_a_lead_run_is_named_by_its_lead_unit_and_email(agent):
    prompt = ModelRequest(parts=[UserPromptPart("Current time: Sunday, November 29, 2026")])
    draft = ModelResponse(
        parts=[ToolCallPart("send_lead_reply", {"body": "Yes"}, tool_call_id="l1")]
    )
    # The agent's note of the name carries an aside; Zillow's form is used instead.
    metadata = lead_metadata(
        [FIRST, OURS, SECOND], name="Casey Lee (signs as C.)", unit="12 Example St Apt 3"
    )
    await save(agent, "zillow-lead-2", [prompt, draft], metadata)
    check = ModelRequest(parts=[UserPromptPart("Scheduled inbox check. Follow the skill.")])
    text = ModelResponse(
        parts=[ToolCallPart("send_sms", {"to": "+14125550123"}, tool_call_id="s1")]
    )
    await save(agent, "check", [check, text], {"trigger_source": "scheduled_check"})

    listed = {item["conversation_id"]: item for item in await list_pending_conversations(agent)}

    lead = listed["zillow-lead-2"]
    assert lead["title"] == lead["participant"] == "Casey Lee · 12-3"
    # The newest email from the lead, without Zillow's form, on one line.
    assert lead["preview"] == "Does Saturday work?"
    assert lead["lead_thread_id"] == "1a2b3c4d5e6f7a8b"
    assert listed["check"]["title"] is None
    assert listed["check"]["participant"] == "Scheduled check"


def test_a_lead_run_label_falls_back_to_the_subject():
    from api.src.zillow_leads.inbox import run_label

    # No saved case: the subject still names the lead and the street.
    bare = {"handler": "zillow_lead_agent", "subjects": [f"Re: {INQUIRY}"], "outcome": {}}
    assert run_label(bare).model_dump() == {"title": "Casey · 12 Example St #3", "email": INQUIRY}
    # An email with only Zillow's form: its subject stands in for its words.
    only_form = {"from_sernia": False, "subject": INQUIRY, "body": f"{FORM}\n- Name: Casey Lee"}
    label = run_label(lead_metadata([only_form]))
    assert label.model_dump() == {"title": "Casey Lee · 12-3", "email": INQUIRY}
    # Nothing to go on at all.
    assert run_label({}).model_dump() == {"title": "Zillow lead", "email": ""}
