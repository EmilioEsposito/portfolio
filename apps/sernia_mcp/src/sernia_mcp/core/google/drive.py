"""Read Drive content with a per-call delegated identity and optional agent export."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from google.auth.transport.requests import AuthorizedSession
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from requests import HTTPError

from sernia_mcp.clients.google_auth import get_delegated_credentials
from sernia_mcp.core.errors import ExternalServiceError

# Only scopes whitelisted for this service account's domain-wide delegation in
# Workspace admin may be requested: Google rejects the WHOLE token request with
# `unauthorized_client` if any single scope is not authorized. `drive.readonly`
# is not whitelisted, and `drive` already covers read access, so request only
# `drive` (same list as api/src/sernia_ai/tools/google_tools.py).
DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive",
]

SHEETS_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
]

# Cap inline content returned to the model. The agent can additionally export full sheet data to its conversation.
_CONTENT_CAP = 8_000
_PDF_BYTES = 25 * 1024 * 1024
_PDF_PAGES = 100
_SHEET_BYTES = 8 * 1024 * 1024
_SHEET_CELLS = 1_000_000
_SHEET_ROWS = 50_000
_SHEET_LIMIT = (
    "Sheet too large for a complete read (50,000 rows, 1,000,000 cells, 8 MiB response). "
    "No data exported. Request a smaller A1 range, such as A1:Z500."
)


def _read_limited(credentials: Any, url: str, limit: int) -> bytes | None:
    """Use the SDK-generated GET URL but avoid buffering a whole response before checking it."""
    with (
        AuthorizedSession(credentials) as session,
        session.get(
            url,
            stream=True,
            headers={"Accept-Encoding": "identity"},
            allow_redirects=False,
            timeout=(5, 30),
        ) as response,
    ):
        response.raise_for_status()
        if (
            response.status_code != 200
            or response.headers.get("Content-Encoding", "identity") != "identity"
        ):
            raise ExternalServiceError("Unexpected Google download response.")
        if int(response.headers.get("Content-Length", "0")) > limit:
            return None
        # Include one sentinel byte for missing lengths and changing files.
        data = response.raw.read(limit + 1)
        return data if len(data) <= limit else None


def _sheet_fits(rows: int, columns: int) -> bool:
    return 0 < rows <= _SHEET_ROWS and 0 < columns and rows * columns <= _SHEET_CELLS


def _column_name(number: int) -> str:
    name = ""
    while number > 0:
        number, index = divmod(number - 1, 26)
        name = chr(ord("A") + index) + name
    return name


@dataclass(frozen=True)
class DriveReads:
    user_email: str
    credentials: Callable[..., Any]
    export: Callable[[str | None, list], str] | None = None

    def _service(self, api: str, version: str) -> tuple[Any, Any]:
        scopes = SHEETS_SCOPES if api == "sheets" else DRIVE_SCOPES
        creds = self.credentials(user_email=self.user_email, scopes=scopes)
        return build(api, version, credentials=creds), creds

    async def google_search_drive(self, query: str, max_results: int = 20) -> str:
        """Search Drive by name and content."""
        return await asyncio.to_thread(self._search, query, max_results)

    async def google_read_sheet(
        self, file_id: str, sheet_name: str | None = None, range: str | None = None
    ) -> str:
        """Read a sheet or A1 range and report available tabs on invalid ranges."""
        rows = await asyncio.to_thread(self._sheet, file_id, sheet_name, range)
        if isinstance(rows, str):
            return rows

        # Only the agent exports data. Keep that side effect on the caller's
        # task so cancelling a pending Google read cannot publish a late CSV.
        extra = self.export(sheet_name, rows) if self.export and len(rows) > 5 else ""
        headers = rows[0]
        lines = [
            " | ".join(str(h) for h in headers),
            "-" * len(" | ".join(str(h) for h in headers)),
        ]
        for row in rows[1:101]:
            padded = list(row) + [""] * (len(headers) - len(row))
            lines.append(" | ".join(str(v) for v in padded))
        if len(rows) > 101:
            lines.append(f"...(showing 100 of {len(rows) - 1} data rows)")

        text = extra + "\n".join(lines)
        if len(text) > _CONTENT_CAP:
            text = text[:_CONTENT_CAP] + "\n...(truncated)"
        return text

    async def google_read_doc(self, file_id: str) -> str:
        """Read a Google document."""
        return await asyncio.to_thread(self._doc, file_id)

    async def google_read_pdf(self, file_id: str) -> str:
        """Extract Drive PDF text or read a native document."""
        return await asyncio.to_thread(self._pdf, file_id)

    def _search(self, query: str, max_results: int) -> str:
        service, _ = self._service("drive", "v3")
        q = f"(name contains '{query}' or fullText contains '{query}') and trashed = false"
        results = (
            service.files()
            .list(
                q=q,
                pageSize=max_results,
                fields="files(id, name, mimeType, modifiedTime, webViewLink)",
            )
            .execute()
        )
        files = results.get("files", [])
        if not files:
            return f"No Drive files found for '{query}'."

        type_label_map = {
            "application/vnd.google-apps.document": "Google Doc",
            "application/vnd.google-apps.spreadsheet": "Google Sheet",
            "application/vnd.google-apps.presentation": "Google Slides",
            "application/vnd.google-apps.folder": "Folder",
            "application/pdf": "PDF",
        }

        lines: list[str] = []
        for f in files:
            mime = f.get("mimeType", "")
            type_label = type_label_map.get(mime, mime.split("/")[-1] if "/" in mime else mime)
            lines.append(
                f"- {f['name']} ({type_label})\n"
                f"  Modified: {f.get('modifiedTime', '?')}\n"
                f"  ID: {f['id']}\n"
                f"  Link: {f.get('webViewLink', 'N/A')}"
            )
        return "\n".join(lines)

    def _sheet(self, file_id: str, sheet_name: str | None, range: str | None) -> list | str:
        service, creds = self._service("sheets", "v4")
        sheets = service.spreadsheets()

        def tabs() -> dict[str, dict]:
            result = sheets.get(
                spreadsheetId=file_id, fields="sheets(properties(title,gridProperties))"
            ).execute()
            return {item["properties"]["title"]: item["properties"] for item in result["sheets"]}

        if not range:
            # Preserve complete-tab exports within budget. Never present a
            # clipped rectangle as the complete sheet.
            available = tabs()
            sheet_name = next(
                (
                    title
                    for title in available
                    if not sheet_name or title.casefold() == sheet_name.casefold()
                ),
                None,
            )
            if sheet_name is None:
                return "Available sheets in this spreadsheet: " + ", ".join(available)
            grid = available[sheet_name].get("gridProperties", {})
            rows, columns = grid.get("rowCount", 0), grid.get("columnCount", 0)
            if not _sheet_fits(rows, columns):
                return _SHEET_LIMIT
            range = f"A1:{_column_name(columns)}{rows}"

        if sheet_name:
            tab = sheet_name.replace("'", "''")
            range = f"'{tab}'!{range}"
        request = sheets.values().get(spreadsheetId=file_id, range=range)
        try:
            content = _read_limited(creds, request.uri, _SHEET_BYTES)
        except HTTPError as error:
            if error.response.status_code in (400, 404):
                try:
                    return "Invalid range. Available sheets in this spreadsheet: " + ", ".join(
                        tabs()
                    )
                except HttpError:
                    pass
            raise
        if content is None:
            return _SHEET_LIMIT
        values = json.loads(content).get("values", [])
        if not values:
            return "Sheet is empty."
        # Include padding added by the CSV writer, even for sparse rows.
        if not _sheet_fits(len(values), max(map(len, values))):
            return _SHEET_LIMIT
        return values

    def _doc(self, file_id: str) -> str:
        service, _ = self._service("docs", "v1")
        doc = service.documents().get(documentId=file_id).execute()
        title = doc.get("title", "(untitled)")

        content_parts: list[str] = []
        for element in doc.get("body", {}).get("content", []):
            paragraph = element.get("paragraph")
            if not paragraph:
                continue
            for pe in paragraph.get("elements", []):
                text_run = pe.get("textRun")
                if text_run:
                    content_parts.append(text_run.get("content", ""))

        text = "".join(content_parts).strip()
        if len(text) > _CONTENT_CAP:
            text = text[:_CONTENT_CAP] + "\n...(truncated)"

        return f"Title: {title}\n\n{text}" if text else f"Title: {title}\n\n(empty document)"

    def _pdf(self, file_id: str) -> str:
        from pypdf import PdfReader
        from pypdf.errors import DeprecationError, FileNotDecryptedError, PyPdfError

        service, creds = self._service("drive", "v3")
        files = service.files()
        meta = files.get(fileId=file_id, fields="name,mimeType,size").execute()
        name = meta.get("name", "unknown")
        mime = meta.get("mimeType")
        if mime == "application/vnd.google-apps.document":
            return self._doc(file_id)
        if mime != "application/pdf":
            return "This Drive file is not a PDF or Google Doc."

        size = str(meta.get("size", ""))
        if len(size) > 20 or not size.isdecimal() or int(size) <= 0:
            return "Cannot verify the PDF size. Check the file in Drive."
        file_size = int(size)
        if file_size > _PDF_BYTES:
            return "PDF exceeds 25 MiB. Select a smaller PDF or split it into sections."

        data = _read_limited(creds, files.get_media(fileId=file_id).uri, file_size)
        if data is None or len(data) != file_size:
            return "PDF size differs from Drive metadata. Check the file and retry."
        if not data.startswith(b"%PDF-"):
            return "The downloaded file has no PDF header."

        text = ""
        try:
            reader = PdfReader(io.BytesIO(data))
            for index, page in enumerate(reader.pages):
                if index >= _PDF_PAGES:
                    return f"PDF: {name}\n\n{text}\n...(stopped after {_PDF_PAGES} pages)"
                extracted = page.extract_text()
                if not extracted:
                    continue
                text += ("\n\n" if text else "") + extracted[:_CONTENT_CAP]
                if len(text) >= _CONTENT_CAP:
                    return f"PDF: {name}\n\n{text[:_CONTENT_CAP]}\n...(truncated)"
        except FileNotDecryptedError:
            return "This PDF requires a password. Open it in Drive."
        except (DeprecationError, PyPdfError):
            return "The PDF could not be parsed. Check the file in Drive."

        if not text.strip():
            return (
                f"PDF '{name}' appears to be image-based (no extractable text). {len(data)} bytes."
            )
        return f"PDF: {name}\n\n{text}"


async def search_drive_core(query: str, *, user_email: str, max_results: int = 20) -> str:
    return await DriveReads(user_email, get_delegated_credentials).google_search_drive(
        query, max_results
    )


async def read_google_sheet_core(
    file_id: str, *, user_email: str, sheet_name: str | None = None, range: str | None = None
) -> str:
    return await DriveReads(user_email, get_delegated_credentials).google_read_sheet(
        file_id, sheet_name, range
    )


async def read_google_doc_core(file_id: str, *, user_email: str) -> str:
    return await DriveReads(user_email, get_delegated_credentials).google_read_doc(file_id)


async def read_drive_pdf_core(file_id: str, *, user_email: str) -> str:
    return await DriveReads(user_email, get_delegated_credentials).google_read_pdf(file_id)
