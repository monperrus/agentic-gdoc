#!/usr/bin/env python3
"""Read and edit Google Docs from an agent-friendly command line."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse


SCOPES = ["https://www.googleapis.com/auth/documents"]
DEFAULT_CREDENTIALS = "credentials.json"
DEFAULT_TOKEN = "token.json"


@dataclass(frozen=True)
class DocRef:
    document_id: str
    tab_id: str | None = None


def parse_doc_ref(value: str, explicit_tab_id: str | None = None) -> DocRef:
    """Parse a Google Docs URL or raw document ID."""
    parsed = urlparse(value)
    document_id = value
    tab_id = explicit_tab_id

    if parsed.scheme and parsed.netloc:
        match = re.search(r"/document/d/([^/]+)", parsed.path)
        if not match:
            raise ValueError(f"Could not find /document/d/<id> in URL: {value}")
        document_id = match.group(1)
        if tab_id is None:
            tab_values = parse_qs(parsed.query).get("tab")
            if tab_values:
                tab_id = tab_values[0]
    elif "/" in value or "?" in value:
        raise ValueError(f"Expected a Google Docs URL or document ID, got: {value}")

    if not re.fullmatch(r"[-_A-Za-z0-9]+", document_id):
        raise ValueError(f"Invalid Google document ID: {document_id}")

    return DocRef(document_id=document_id, tab_id=tab_id)


def load_service(credentials_path: str, token_path: str) -> Any:
    try:
        import google.auth
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise SystemExit(
            "Missing Google API packages. Install them with:\n"
            "  python3 -m pip install -r requirements.txt"
        ) from exc

    creds = None
    token = Path(token_path)
    if token.exists():
        creds = Credentials.from_authorized_user_file(str(token), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            client_secret = Path(credentials_path)
            if not client_secret.exists():
                try:
                    adc_creds, _ = google.auth.default(scopes=SCOPES)
                    return build("docs", "v1", credentials=adc_creds)
                except Exception as adc_exc:
                    raise SystemExit(
                        f"Missing OAuth client file {credentials_path!r}, and no usable "
                        "Application Default Credentials were found.\n"
                        "Use one of these auth paths:\n"
                        "  1. Create an OAuth desktop client in Google Cloud, download it as "
                        f"{DEFAULT_CREDENTIALS}, then run this command again.\n"
                        "  2. Run `gcloud auth application-default login --scopes="
                        "https://www.googleapis.com/auth/documents`.\n"
                        "  3. Set GOOGLE_APPLICATION_CREDENTIALS to a service-account JSON file "
                        "and share the document with that service account."
                    ) from adc_exc
            flow = InstalledAppFlow.from_client_secrets_file(str(client_secret), SCOPES)
            creds = flow.run_local_server(port=0)

        token.write_text(creds.to_json(), encoding="utf-8")

    return build("docs", "v1", credentials=creds)


def get_document(service: Any, doc_ref: DocRef) -> dict[str, Any]:
    return (
        service.documents()
        .get(documentId=doc_ref.document_id, includeTabsContent=True)
        .execute()
    )


def iter_tabs(document: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []

    def walk(tab: dict[str, Any], depth: int = 0) -> None:
        props = tab.get("tabProperties", {})
        doc_tab = tab.get("documentTab", {})
        found.append(
            {
                "id": props.get("tabId"),
                "title": props.get("title"),
                "depth": depth,
                "body": doc_tab.get("body", {}),
                "raw": tab,
            }
        )
        for child in tab.get("childTabs", []):
            walk(child, depth + 1)

    for tab in document.get("tabs", []):
        walk(tab)

    if not found and "body" in document:
        found.append(
            {
                "id": None,
                "title": document.get("title"),
                "depth": 0,
                "body": document.get("body", {}),
                "raw": document,
            }
        )

    return found


def select_tabs(document: dict[str, Any], tab_id: str | None) -> list[dict[str, Any]]:
    tabs = iter_tabs(document)
    if tab_id is None:
        return tabs

    selected = [tab for tab in tabs if tab["id"] == tab_id]
    if not selected:
        known = ", ".join(tab["id"] or "<legacy-body>" for tab in tabs)
        raise SystemExit(f"Tab {tab_id!r} was not found. Known tabs: {known}")
    return selected


def extract_text_from_structural_elements(elements: list[dict[str, Any]]) -> str:
    text: list[str] = []

    for element in elements:
        if "paragraph" in element:
            for paragraph_element in element["paragraph"].get("elements", []):
                text_run = paragraph_element.get("textRun")
                if text_run:
                    text.append(text_run.get("content", ""))
        elif "table" in element:
            table = element["table"]
            for row in table.get("tableRows", []):
                for cell in row.get("tableCells", []):
                    text.append(extract_text_from_structural_elements(cell.get("content", [])))
        elif "tableOfContents" in element:
            toc = element["tableOfContents"]
            text.append(extract_text_from_structural_elements(toc.get("content", [])))

    return "".join(text)


def tab_text(tab: dict[str, Any]) -> str:
    return extract_text_from_structural_elements(tab.get("body", {}).get("content", []))


def tab_end_index(tab: dict[str, Any]) -> int:
    content = tab.get("body", {}).get("content", [])
    if not content:
        return 1
    return int(content[-1].get("endIndex", 1))


def location(index: int, tab_id: str | None) -> dict[str, Any]:
    loc: dict[str, Any] = {"index": index}
    if tab_id:
        loc["tabId"] = tab_id
    return loc


def end_of_segment_location(tab_id: str | None) -> dict[str, Any]:
    loc: dict[str, Any] = {}
    if tab_id:
        loc["tabId"] = tab_id
    return loc


def range_payload(start: int, end: int, tab_id: str | None) -> dict[str, Any]:
    payload: dict[str, Any] = {"startIndex": start, "endIndex": end}
    if tab_id:
        payload["tabId"] = tab_id
    return payload


def build_replace_request(old: str, new: str, tab_id: str | None, match_case: bool) -> dict[str, Any]:
    request: dict[str, Any] = {
        "replaceAllText": {
            "containsText": {"text": old, "matchCase": match_case},
            "replaceText": new,
        }
    }
    if tab_id:
        request["replaceAllText"]["tabsCriteria"] = {"tabIds": [tab_id]}
    return request


def build_append_request(text: str, tab_id: str | None) -> dict[str, Any]:
    return {
        "insertText": {
            "endOfSegmentLocation": end_of_segment_location(tab_id),
            "text": text,
        }
    }


def build_insert_request(index: int, text: str, tab_id: str | None) -> dict[str, Any]:
    return {"insertText": {"location": location(index, tab_id), "text": text}}


def build_delete_request(start: int, end: int, tab_id: str | None) -> dict[str, Any]:
    if end <= start:
        raise ValueError("--end must be greater than --start")
    return {"deleteContentRange": {"range": range_payload(start, end, tab_id)}}


def build_set_text_requests(document: dict[str, Any], tab_id: str | None, text: str) -> list[dict[str, Any]]:
    selected = select_tabs(document, tab_id)
    if len(selected) != 1:
        raise SystemExit("set-text needs one tab. Pass --tab-id or use a URL with ?tab=<id>.")

    selected_tab_id = selected[0]["id"] if tab_id else None
    end = tab_end_index(selected[0])
    requests: list[dict[str, Any]] = []
    if end > 2:
        requests.append(build_delete_request(1, end - 1, selected_tab_id))
    if text:
        requests.append(build_insert_request(1, text, selected_tab_id))
    return requests


def execute_batch_update(service: Any, doc_ref: DocRef, requests: list[dict[str, Any]]) -> dict[str, Any]:
    return (
        service.documents()
        .batchUpdate(documentId=doc_ref.document_id, body={"requests": requests})
        .execute()
    )


def describe_google_api_error(exc: Exception) -> str | None:
    try:
        from google.auth.exceptions import RefreshError
        from googleapiclient.errors import HttpError
    except ImportError:
        return None

    if isinstance(exc, RefreshError):
        return (
            "Google credentials could not be refreshed. Re-run authentication, for example:\n"
            "  gcloud auth application-default login --scopes="
            "https://www.googleapis.com/auth/documents"
        )

    if isinstance(exc, HttpError):
        status = getattr(exc.resp, "status", None)
        content = exc.content.decode("utf-8", errors="replace") if isinstance(exc.content, bytes) else str(exc.content)
        try:
            error = json.loads(content).get("error", {})
            error_message = error.get("message")
            error_reason = (
                error.get("errors", [{}])[0].get("reason")
                or error.get("details", [{}])[0].get("reason")
            )
        except Exception:
            error_message = None
            error_reason = None
        if "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in content or "insufficient authentication scopes" in content:
            return (
                "Google returned 403: the active credentials do not include the Docs scope.\n"
                "Refresh ADC with:\n"
                "  gcloud auth application-default login --scopes="
                "https://www.googleapis.com/auth/documents\n"
                "Or use an OAuth desktop credentials.json flow."
            )
        if status == 403:
            detail = f" Reason: {error_reason}." if error_reason else ""
            message = f" Message: {error_message}." if error_message else ""
            return (
                "Google returned 403. The Docs API may be disabled for the project, or the "
                f"authenticated account may not have access to this document.{detail}{message}"
            )
        if status == 404:
            return "Google returned 404. Check the document ID and whether the authenticated account can access it."
        return f"Google API request failed with HTTP {status}: {content}"

    return None


def read_stdin_if_needed(value: str | None) -> str:
    if value == "-":
        return sys.stdin.read()
    return value or ""


def print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


def credentials_from_args(args: argparse.Namespace) -> tuple[str, str]:
    credentials = args.credentials or os.environ.get("GDOC_HELPER_CREDENTIALS") or DEFAULT_CREDENTIALS
    token = args.token or os.environ.get("GDOC_HELPER_TOKEN") or DEFAULT_TOKEN
    return credentials, token


def command_read(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    service = load_service(*credentials_from_args(args))
    document = get_document(service, doc_ref)
    tabs = select_tabs(document, doc_ref.tab_id)

    if args.format == "json":
        print_json(
            {
                "documentId": doc_ref.document_id,
                "title": document.get("title"),
                "revisionId": document.get("revisionId"),
                "tabs": [
                    {
                        "id": tab["id"],
                        "title": tab["title"],
                        "depth": tab["depth"],
                        "startIndex": 1,
                        "endIndex": tab_end_index(tab),
                        "text": tab_text(tab),
                    }
                    for tab in tabs
                ],
            }
        )
        return 0

    if len(tabs) == 1:
        print(tab_text(tabs[0]), end="")
        return 0

    chunks = []
    for tab in tabs:
        indent = "  " * tab["depth"]
        chunks.append(f"=== {indent}{tab['title']} ({tab['id']}) ===\n{tab_text(tab)}")
    print("\n".join(chunks), end="")
    return 0


def command_list_tabs(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    service = load_service(*credentials_from_args(args))
    document = get_document(service, doc_ref)
    print_json(
        [
            {
                "id": tab["id"],
                "title": tab["title"],
                "depth": tab["depth"],
                "endIndex": tab_end_index(tab),
            }
            for tab in iter_tabs(document)
        ]
    )
    return 0


def maybe_apply(args: argparse.Namespace, doc_ref: DocRef, requests: list[dict[str, Any]]) -> int:
    payload = {"documentId": doc_ref.document_id, "requests": requests}
    if args.dry_run:
        print_json(payload)
        return 0

    if not requests:
        print_json({"documentId": doc_ref.document_id, "requests": [], "status": "no-op"})
        return 0

    service = load_service(*credentials_from_args(args))
    response = execute_batch_update(service, doc_ref, requests)
    print_json(response)
    return 0


def command_replace(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    request = build_replace_request(args.old, read_stdin_if_needed(args.new), doc_ref.tab_id, args.match_case)
    return maybe_apply(args, doc_ref, [request])


def command_append(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    return maybe_apply(args, doc_ref, [build_append_request(read_stdin_if_needed(args.text), doc_ref.tab_id)])


def command_insert(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    return maybe_apply(
        args,
        doc_ref,
        [build_insert_request(args.index, read_stdin_if_needed(args.text), doc_ref.tab_id)],
    )


def command_delete(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    return maybe_apply(args, doc_ref, [build_delete_request(args.start, args.end, doc_ref.tab_id)])


def command_set_text(args: argparse.Namespace) -> int:
    doc_ref = parse_doc_ref(args.document, args.tab_id)
    text = read_stdin_if_needed(args.text)

    if args.dry_run and args.end_index:
        fake_document = {
            "tabs": [
                {
                    "tabProperties": {"tabId": doc_ref.tab_id},
                    "documentTab": {"body": {"content": [{"endIndex": args.end_index}]}},
                }
            ]
        }
        requests = build_set_text_requests(fake_document, doc_ref.tab_id, text)
        return maybe_apply(args, doc_ref, requests)

    service = load_service(*credentials_from_args(args))
    document = get_document(service, doc_ref)
    requests = build_set_text_requests(document, doc_ref.tab_id, text)
    if args.dry_run:
        print_json({"documentId": doc_ref.document_id, "requests": requests})
        return 0
    response = execute_batch_update(service, doc_ref, requests)
    print_json(response)
    return 0


def add_common_auth_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--credentials",
        help=(
            f"OAuth desktop client JSON path. Default: {DEFAULT_CREDENTIALS}. "
            "Can also be set with GDOC_HELPER_CREDENTIALS. If missing, ADC is used."
        ),
    )
    parser.add_argument(
        "--token",
        help=(
            f"OAuth token cache path for --credentials flow. Default: {DEFAULT_TOKEN}. "
            "Can also be set with GDOC_HELPER_TOKEN."
        ),
    )
    parser.add_argument("--tab-id", help="Override the tab ID. URL ?tab=<id> is used by default.")


def add_dry_run_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help="Print the Docs API batchUpdate JSON only.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="./gdoc-helper.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Read and edit Google Docs using the official Docs API.",
        epilog=textwrap.dedent(
            """\
            Agent workflow:
              1. Use read --format json or list-tabs to inspect tab IDs and Docs UTF-16 indexes.
              2. Use edit commands with --dry-run to inspect the batchUpdate JSON.
              3. Re-run without --dry-run to apply. Write commands print the API response JSON.

            Auth:
              Install dependencies with: python3 -m pip install -r requirements.txt
              Preferred local auth: ./gdoc-helper.py ... --credentials google-credentials-dl-gdocs.json
              ADC fallback: gcloud auth application-default login --client-id-file=google-credentials-dl-gdocs.json --scopes=https://www.googleapis.com/auth/documents
              The authenticated account must have edit access to the document.

            Examples:
              ./gdoc-helper.py read 'https://docs.google.com/document/d/DOC_ID/edit?tab=t.0' --format json
              ./gdoc-helper.py replace 'https://docs.google.com/document/d/DOC_ID/edit?tab=t.0' --old 'foo bar' --new '2026-05-27' --dry-run
              ./gdoc-helper.py append DOC_ID --tab-id t.0 --text $'\\nNew paragraph.\\n'
              printf 'Full replacement text\\n' | ./gdoc-helper.py set-text DOC_ID --tab-id t.0 --text -
            """
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    read = subparsers.add_parser("read", help="Read document text.")
    read.add_argument("document", help="Google Docs URL or document ID.")
    read.add_argument("--format", choices=["text", "json"], default="text")
    add_common_auth_flags(read)
    read.set_defaults(func=command_read)

    tabs = subparsers.add_parser("list-tabs", help="List document tabs and text index ranges.")
    tabs.add_argument("document", help="Google Docs URL or document ID.")
    add_common_auth_flags(tabs)
    tabs.set_defaults(func=command_list_tabs)

    replace = subparsers.add_parser("replace", help="Replace all occurrences of text.")
    replace.add_argument("document", help="Google Docs URL or document ID.")
    replace.add_argument("--old", required=True, help="Text to find.")
    replace.add_argument("--new", required=True, help="Replacement text. Use '-' to read stdin.")
    replace.add_argument("--match-case", action="store_true")
    add_common_auth_flags(replace)
    add_dry_run_flag(replace)
    replace.set_defaults(func=command_replace)

    append = subparsers.add_parser("append", help="Append text before the final body newline.")
    append.add_argument("document", help="Google Docs URL or document ID.")
    append.add_argument("--text", required=True, help="Text to append. Use '-' to read stdin.")
    add_common_auth_flags(append)
    add_dry_run_flag(append)
    append.set_defaults(func=command_append)

    insert = subparsers.add_parser("insert", help="Insert text at a Docs UTF-16 index.")
    insert.add_argument("document", help="Google Docs URL or document ID.")
    insert.add_argument("--index", required=True, type=int)
    insert.add_argument("--text", required=True, help="Text to insert. Use '-' to read stdin.")
    add_common_auth_flags(insert)
    add_dry_run_flag(insert)
    insert.set_defaults(func=command_insert)

    delete = subparsers.add_parser("delete-range", help="Delete content in a Docs UTF-16 index range.")
    delete.add_argument("document", help="Google Docs URL or document ID.")
    delete.add_argument("--start", required=True, type=int)
    delete.add_argument("--end", required=True, type=int)
    add_common_auth_flags(delete)
    add_dry_run_flag(delete)
    delete.set_defaults(func=command_delete)

    set_text = subparsers.add_parser("set-text", help="Replace all body text in a single tab.")
    set_text.add_argument("document", help="Google Docs URL or document ID.")
    set_text.add_argument("--text", required=True, help="Replacement text. Use '-' to read stdin.")
    set_text.add_argument(
        "--end-index",
        type=int,
        help="For --dry-run only: use this end index instead of fetching the document.",
    )
    add_common_auth_flags(set_text)
    add_dry_run_flag(set_text)
    set_text.set_defaults(func=command_set_text)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ValueError as exc:
        parser.error(str(exc))
        return 2
    except Exception as exc:
        message = describe_google_api_error(exc)
        if message:
            print(message, file=sys.stderr)
            return 1
        raise


if __name__ == "__main__":
    raise SystemExit(main())
