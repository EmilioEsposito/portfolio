"""Every tool that writes an email reads the body rule from one place.

``EmailBodyText`` and ``EmailBodyHtml`` in ``google_tools.py`` hold the wording
the model reads for ``body`` and ``body_html``: when an email gets an HTML body
and how plain that HTML is. A tool that described those parameters itself would
let the copies drift, so the model would format the same email differently
depending on which tool it reached for.
"""

from api.src.sernia_ai.tools.google_tools import EmailBodyHtml, EmailBodyText, google_toolset
from api.src.sernia_ai.tools.scheduling_tools import scheduling_toolset


def _wording(body_type) -> str:
    (field,) = body_type.__metadata__
    return field.description


def _schemas_of_tools_with_an_html_body() -> dict[str, dict]:
    return {
        name: tool.tool_def.parameters_json_schema
        for toolset in (google_toolset, scheduling_toolset)
        for name, tool in toolset.tools.items()
        if "body_html" in tool.tool_def.parameters_json_schema["properties"]
    }


def test_tools_with_an_html_body_share_one_wording():
    schemas = _schemas_of_tools_with_an_html_body()
    assert {"send_email", "save_email_draft"} <= set(schemas)

    for name, schema in schemas.items():
        properties = schema["properties"]
        assert properties["body"]["description"] == _wording(EmailBodyText), name
        assert properties["body_html"]["description"] == _wording(EmailBodyHtml), name


def test_the_text_body_is_required_and_the_html_body_is_not():
    for name, schema in _schemas_of_tools_with_an_html_body().items():
        assert "body" in schema["required"], name
        assert "body_html" not in schema["required"], name
        assert schema["properties"]["body_html"]["default"] == "", name
