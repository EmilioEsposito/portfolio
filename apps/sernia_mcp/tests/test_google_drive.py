"""Unit tests for ``core.google.drive``.

Mocks the ``googleapiclient.discovery.build``-returned service, so these
run without API keys. Pins the contract sernia_ai had: invalid sheet
name falls back to listing available sheet names; large sheets are
capped; empty sheets return a clear message.
"""

from __future__ import annotations

import io
import json
import zlib
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# search_drive_core
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_drive_returns_formatted_listing():
    fake_service = MagicMock()
    fake_service.files().list().execute.return_value = {
        "files": [
            {
                "id": "abc123",
                "name": "Tenants 2026.gsheet",
                "mimeType": "application/vnd.google-apps.spreadsheet",
                "modifiedTime": "2026-04-20T10:00:00Z",
                "webViewLink": "https://docs.google.com/spreadsheets/abc123",
            },
        ]
    }
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import search_drive_core

        out = await search_drive_core("Tenants", user_email="agent@serniacapital.com")

    assert "Tenants 2026.gsheet" in out
    assert "Google Sheet" in out
    assert "abc123" in out


@pytest.mark.asyncio
async def test_search_drive_handles_empty_results():
    fake_service = MagicMock()
    fake_service.files().list().execute.return_value = {"files": []}
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import search_drive_core

        out = await search_drive_core("no-such-thing", user_email="agent@serniacapital.com")

    assert "No Drive files found" in out


# ---------------------------------------------------------------------------
# read_google_sheet_core
# ---------------------------------------------------------------------------


def _mock_sheets_service(monkeypatch, values_response: dict, meta_response: dict | None = None):
    from sernia_mcp.core.google import drive

    service = MagicMock()
    monkeypatch.setattr(drive, "_read_limited", lambda *args: json.dumps(values_response).encode())
    if meta_response is not None:
        service.spreadsheets().get().execute.return_value = meta_response
    else:
        service.spreadsheets().get().execute.return_value = {
            "sheets": [
                {
                    "properties": {
                        "title": "Empty",
                        "gridProperties": {"rowCount": 10, "columnCount": 2},
                    }
                }
            ]
        }
    return service


@pytest.mark.asyncio
async def test_read_sheet_with_explicit_sheet_and_range(monkeypatch):
    fake_service = _mock_sheets_service(
        monkeypatch,
        values_response={
            "values": [
                ["Property", "Unit", "Tenant"],
                ["319", "01", "Anna"],
                ["319", "02", "Bob"],
            ]
        },
    )
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import read_google_sheet_core

        out = await read_google_sheet_core(
            "abc123",
            user_email="agent@serniacapital.com",
            sheet_name="Roster",
            range="A1:C3",
        )

    assert "Property | Unit | Tenant" in out
    assert "319 | 01 | Anna" in out
    # The values().get(...) call should have used the quoted A1 form
    fake_service.spreadsheets().values().get.assert_called_with(
        spreadsheetId="abc123", range="'Roster'!A1:C3"
    )


@pytest.mark.asyncio
async def test_read_sheet_defaults_to_first_sheet_when_no_args(monkeypatch):
    """No sheet_name + no range → fetch metadata, pick first sheet's title."""
    fake_service = _mock_sheets_service(
        monkeypatch,
        values_response={"values": [["A", "B"], ["1", "2"]]},
        meta_response={
            "sheets": [
                {
                    "properties": {
                        "title": "Main",
                        "gridProperties": {"rowCount": 500, "columnCount": 28},
                    }
                }
            ]
        },
    )
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import read_google_sheet_core

        out = await read_google_sheet_core("abc123", user_email="agent@serniacapital.com")

    assert "A | B" in out
    fake_service.spreadsheets().values().get.assert_called_with(
        spreadsheetId="abc123", range="'Main'!A1:AB500"
    )


@pytest.mark.asyncio
async def test_read_sheet_invalid_range_returns_available_sheet_names(monkeypatch):
    """The fallback is load-bearing: the agent guesses sheet names, and a 400
    response with a list of valid names lets it retry without our help.
    """
    from requests import HTTPError

    from sernia_mcp.core.google import drive

    fake_service = MagicMock()
    err = HTTPError(response=MagicMock(status_code=400))
    monkeypatch.setattr(drive, "_read_limited", MagicMock(side_effect=err))
    fake_service.spreadsheets().get().execute.return_value = {
        "sheets": [
            {"properties": {"title": "Tenants"}},
            {"properties": {"title": "Vendors"}},
        ]
    }
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import read_google_sheet_core

        out = await read_google_sheet_core(
            "abc123",
            user_email="agent@serniacapital.com",
            sheet_name="Wrong Name",
            range="A1:C10",
        )

    assert "Available sheets" in out
    assert "Tenants" in out
    assert "Vendors" in out


@pytest.mark.asyncio
async def test_read_sheet_caps_at_100_data_rows(monkeypatch):
    headers = ["Col"]
    data = [[str(i)] for i in range(250)]
    fake_service = _mock_sheets_service(monkeypatch, values_response={"values": [headers, *data]})
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import read_google_sheet_core

        out = await read_google_sheet_core(
            "abc123",
            user_email="agent@serniacapital.com",
            sheet_name="x",
            range="A1:A300",
        )

    assert "showing 100 of 250 data rows" in out


@pytest.mark.asyncio
async def test_read_sheet_empty_returns_message(monkeypatch):
    fake_service = _mock_sheets_service(monkeypatch, values_response={"values": []})
    with (
        patch("sernia_mcp.core.google.drive.build", return_value=fake_service),
        patch(
            "sernia_mcp.core.google.drive.get_delegated_credentials",
            return_value=MagicMock(),
        ),
    ):
        from sernia_mcp.core.google.drive import read_google_sheet_core

        out = await read_google_sheet_core(
            "abc123",
            user_email="agent@serniacapital.com",
            sheet_name="Empty",
        )

    assert out == "Sheet is empty."


@pytest.mark.parametrize(
    "metadata, explanation",
    [
        ({"mimeType": "application/pdf", "size": "26214401"}, "25 MiB"),
        ({"mimeType": "application/pdf"}, "size"),
        ({"mimeType": "application/pdf", "size": "invalid"}, "size"),
        ({"mimeType": "application/zip", "size": "1"}, "PDF"),
    ],
)
async def test_pdf_refused_before_media_request(monkeypatch, metadata, explanation):
    from sernia_mcp.core.google import drive

    service = MagicMock()
    service.files().get().execute.return_value = metadata
    service.files().get_media.side_effect = AssertionError("unexpected download")
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    result = await drive.DriveReads("test@example.org", MagicMock()).google_read_pdf("fake")
    assert explanation in result
    service.files().get_media.assert_not_called()


async def test_large_tab_requires_a_range_without_publishing_a_partial_export(monkeypatch):
    from sernia_mcp.core.google import drive

    service = _mock_sheets_service(
        monkeypatch,
        {"values": [["Title"]] * 6},
        {
            "sheets": [
                {
                    "properties": {
                        "title": "Huge",
                        "gridProperties": {
                            "rowCount": 100000,
                            "columnCount": 50,
                        },
                    }
                }
            ]
        },
    )
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    export = MagicMock(return_value="exported")
    reader = drive.DriveReads("test@example.org", MagicMock(), export)
    result = await reader.google_read_sheet("fake", sheet_name="Huge")
    assert "range" in result.lower()
    export.assert_not_called()
    service.spreadsheets().values().get.assert_not_called()


@pytest.mark.parametrize("declared", [None, "1", "10000"])
def test_stream_length_is_enforced_before_parsing(monkeypatch, declared):
    from sernia_mcp.core.google import drive

    auth = MagicMock()
    monkeypatch.setattr(drive, "AuthorizedSession", auth)
    get = auth.return_value.__enter__.return_value.get
    response = get.return_value.__enter__.return_value
    response.status_code = 200
    response.headers = {"Content-Length": declared} if declared else {}
    response.raw = io.BytesIO(b"X" * 10000)
    assert drive._read_limited("caller", "https://example.invalid/file", 40) is None
    assert response.raw.tell() == (0 if declared == "10000" else 41)
    auth.assert_called_once_with("caller")
    assert get.call_args.kwargs["stream"]
    response.raw = io.BytesIO(b"safe")
    response.headers = {"Content-Length": "4"}
    assert drive._read_limited("caller", "https://example.invalid/file", 4) == b"safe"


@pytest.mark.parametrize(
    "data, message",
    [(None, "size differs"), (b"%PDF", "size differs"), (b"12345678", "no PDF header")],
)
async def test_changed_or_non_pdf_body_is_not_parsed(monkeypatch, data, message):
    from sernia_mcp.core.google import drive

    service = MagicMock()
    service.files().get().execute.return_value = {"mimeType": "application/pdf", "size": "8"}
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    read = MagicMock(return_value=data)
    monkeypatch.setattr(drive, "_read_limited", read)
    with patch("pypdf.PdfReader") as parse:
        result = await drive.DriveReads("test@example.org", MagicMock()).google_read_pdf("fake")
    assert message in result
    parse.assert_not_called()
    assert read.call_args.args[-1] == 8


@pytest.mark.parametrize("page_text, max_calls", [("a" * 8100, 1), ("", 100)])
async def test_pdf_stops_extracting_at_text_or_page_budget(monkeypatch, page_text, max_calls):
    from sernia_mcp.core.google import drive

    service = MagicMock()
    service.files().get().execute.return_value = {"mimeType": "application/pdf", "size": "8"}
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    monkeypatch.setattr(drive, "_read_limited", lambda *args: b"%PDF-1.7")
    page = MagicMock()
    page.extract_text.return_value = page_text
    with patch("pypdf.PdfReader", return_value=MagicMock(pages=[page] * 102, is_encrypted=False)):
        out = await drive.DriveReads("test@example.org", MagicMock()).google_read_pdf("fake")
    assert page.extract_text.call_count == max_calls
    assert ("truncated" if page_text else "stopped after") in out


async def test_large_explicit_range_cannot_export_partial_or_oversized_data(monkeypatch):
    from sernia_mcp.core.google import drive

    service = MagicMock()
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    export = MagicMock(return_value="exported")
    reader = drive.DriveReads("test@example.org", MagicMock(), export)
    read = MagicMock(return_value=None)
    monkeypatch.setattr(drive, "_read_limited", read)
    assert "smaller" in await reader.google_read_sheet("fake", range="A:A")
    assert read.call_args.args[-1] == 8 * 1024 * 1024
    monkeypatch.setattr(drive, "_SHEET_CELLS", 10)
    read.return_value = json.dumps(
        {"values": [["A", "B"], ["1"], ["2"], ["3"], ["4"], ["5"]]}
    ).encode()
    assert "smaller" in await reader.google_read_sheet("fake", range="A1:B6")
    export.assert_not_called()


async def test_a_complete_supported_sheet_is_exported(monkeypatch):
    from sernia_mcp.core.google import drive

    values = [["Unit", "Name"], *[[str(n), "Test"] for n in range(200)]]
    service = _mock_sheets_service(
        monkeypatch,
        {"values": values},
        {
            "sheets": [
                {
                    "properties": {
                        "title": "Pat's list",
                        "gridProperties": {"rowCount": 1500, "columnCount": 26},
                    }
                }
            ]
        },
    )
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    export = MagicMock(return_value="exported")
    out = await drive.DriveReads("test@example.org", MagicMock(), export).google_read_sheet(
        "fake", sheet_name="Pat's List"
    )
    assert "showing 100 of 200" in out
    service.spreadsheets().values().get.assert_called_once_with(
        spreadsheetId="fake", range="'Pat''s list'!A1:Z1500"
    )
    export.assert_called_once_with("Pat's List", values)


async def test_valid_blank_pdf_through_stream_and_real_parser(monkeypatch):
    from pypdf import PdfWriter

    from sernia_mcp.core.google import drive

    data = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.write(data)
    size = data.tell()
    data.seek(0)
    service = MagicMock()
    service.files().get().execute.return_value = {"mimeType": "application/pdf", "size": str(size)}
    service.files().get_media.return_value.uri = "https://example.invalid/file"
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    auth = MagicMock()
    monkeypatch.setattr(drive, "AuthorizedSession", auth)
    response = auth.return_value.__enter__.return_value.get.return_value.__enter__.return_value
    response.status_code = 200
    response.headers = {"Content-Length": str(size)}
    response.raw = data
    out = await drive.DriveReads("test@example.org", MagicMock()).google_read_pdf("fake")
    assert "no extractable text" in out and f"{size} bytes" in out


async def test_pdf_with_a_short_filter_name_gets_a_clear_message(monkeypatch):
    # pypdf 7 raises DeprecationError, which is not a PyPdfError, for `/Filter /Fl`.
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, EncodedStreamObject, NameObject

    from sernia_mcp.core.google import drive

    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject()})
    content = EncodedStreamObject()
    content._data = zlib.compress(b"BT (Hello) Tj ET")
    content[NameObject("/Filter")] = NameObject("/Fl")
    page[NameObject("/Contents")] = writer._add_object(content)
    output = io.BytesIO()
    writer.write(output)
    data = output.getvalue()
    assert b"/Filter /Fl\n" in data
    service = MagicMock()
    service.files().get().execute.return_value = {
        "mimeType": "application/pdf",
        "size": str(len(data)),
    }
    monkeypatch.setattr(drive, "build", lambda *a, **kw: service)
    monkeypatch.setattr(drive, "_read_limited", lambda *args: data)
    out = await drive.DriveReads("test@example.org", MagicMock()).google_read_pdf("fake")
    assert out == "The PDF could not be parsed. Check the file in Drive."
