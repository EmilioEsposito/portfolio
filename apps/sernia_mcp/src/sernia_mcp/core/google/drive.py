"""Read Drive content with a per-call delegated identity and optional agent export."""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from sernia_mcp.clients.google_auth import get_delegated_credentials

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


@dataclass(frozen=True)
class DriveReads:
    user_email: str
    credentials: Callable[..., Any]
    export: Callable[[str | None, list], str] | None = None

    def _service(self, api: str, version: str):
        scopes = SHEETS_SCOPES if api == "sheets" else DRIVE_SCOPES
        creds = self.credentials(user_email=self.user_email, scopes=scopes)
        return build(api, version, credentials=creds)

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

        text = "\n".join(lines)
        if len(text) > _CONTENT_CAP:
            text = text[:_CONTENT_CAP] + "\n...(truncated)"
        return extra + text

    async def google_read_doc(self, file_id: str) -> str:
        """Read a Google document."""
        return await asyncio.to_thread(self._doc, file_id)

    async def google_read_pdf(self, file_id: str) -> str:
        """Extract Drive PDF text or read a native document."""
        return await asyncio.to_thread(self._pdf, file_id)

    def _search(self, query: str, max_results: int) -> str:
        service = self._service("drive", "v3")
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
        service = self._service("sheets", "v4")

        if range and sheet_name:
            range_str = f"'{sheet_name}'!{range}"
        elif sheet_name:
            range_str = sheet_name
        elif range:
            range_str = range
        else:
            range_str = ""

        try:
            if range_str:
                result = (
                    service.spreadsheets()
                    .values()
                    .get(spreadsheetId=file_id, range=range_str)
                    .execute()
                )
            else:
                meta = service.spreadsheets().get(spreadsheetId=file_id).execute()
                first_sheet = meta["sheets"][0]["properties"]["title"]
                result = (
                    service.spreadsheets()
                    .values()
                    .get(spreadsheetId=file_id, range=first_sheet)
                    .execute()
                )
        except HttpError as e:
            if e.resp.status in (400, 404):
                try:
                    meta = service.spreadsheets().get(spreadsheetId=file_id).execute()
                    available = [s["properties"]["title"] for s in meta["sheets"]]
                    return (
                        f"Error: {e._get_reason()}. "
                        f"Available sheets in this spreadsheet: {', '.join(available)}"
                    )
                except Exception:
                    pass
            raise

        rows = result.get("values", [])
        if not rows:
            return "Sheet is empty."

        return rows

    def _doc(self, file_id: str) -> str:
        service = self._service("docs", "v1")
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
        service = self._service("drive", "v3")
        meta = service.files().get(fileId=file_id, fields="name,mimeType").execute()
        name = meta.get("name", "unknown")
        mime = meta.get("mimeType", "")

        if mime == "application/vnd.google-apps.document":
            return self._doc(file_id)

        request = service.files().get_media(fileId=file_id)
        buffer = io.BytesIO()
        downloader = MediaIoBaseDownload(buffer, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()

        pdf_bytes = buffer.getvalue()

        try:
            from pypdf import PdfReader
        except ImportError:
            return f"PDF '{name}' downloaded ({len(pdf_bytes)} bytes) but pypdf is not installed for text extraction."

        reader = PdfReader(io.BytesIO(pdf_bytes))
        text_parts: list[str] = []
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text_parts.append(page_text)
        text = "\n\n".join(text_parts)

        if not text.strip():
            return f"PDF '{name}' appears to be image-based (no extractable text). {len(pdf_bytes)} bytes."

        if len(text) > _CONTENT_CAP:
            text = text[:_CONTENT_CAP] + "\n...(truncated)"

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
