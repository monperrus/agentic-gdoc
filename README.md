# Google Docs Agent Helper

This repo provides `./gdoc-helper.py`, a small command-line bridge that lets an agent read and edit a Google Doc through the official Google Docs API. It is designed for Claude, Codex, or similar agents that need deterministic shell commands instead of browser automation.

The helper accepts either a Google Docs URL or a raw document ID. If the URL contains `?tab=<id>`, the helper uses that Google Docs tab automatically. You can also pass `--tab-id` explicitly.

## Setup

Install the Python dependencies:

```bash
python3 -m pip install -r requirements.txt
```

Use an OAuth Desktop client from the Google Cloud project that owns the app. Keep the downloaded client JSON local and untracked, for example:

```bash
./gdoc-helper.py read DOC_ID --credentials google-credentials.json
```

Application Default Credentials also work when they were created with the right client and Docs scope:

```bash
gcloud auth application-default login \
  --client-id-file=google-credentials-dl-gdocs.json \
  --scopes=https://www.googleapis.com/auth/documents
```

The authenticated account must have access to the target Google Doc. For writes, it needs edit access.

## Agent Workflow

Start by inspecting the document:

```bash
./gdoc-helper.py read 'https://docs.google.com/document/d/DOC_ID/edit?tab=t.0' --format json
./gdoc-helper.py list-tabs DOC_ID
```

Use `--dry-run` before writes to see the exact `documents.batchUpdate` request that will be sent:

```bash
./gdoc-helper.py replace DOC_ID --tab-id t.0 --old 'foo bar' --new '2026-05-27' --dry-run
```

Apply the edit by removing `--dry-run`:

```bash
./gdoc-helper.py replace DOC_ID --tab-id t.0 --old 'foo bar' --new '2026-05-27'
```

The write commands print the Google Docs API response JSON. For `replace`, check `occurrencesChanged` to confirm how many matches were changed. Read the document again afterward when the task needs verification.

## Commands

```bash
./gdoc-helper.py read DOC_OR_URL [--format text|json]
./gdoc-helper.py list-tabs DOC_OR_URL
./gdoc-helper.py replace DOC_OR_URL --old OLD --new NEW [--match-case] [--dry-run]
./gdoc-helper.py append DOC_OR_URL --text TEXT [--dry-run]
./gdoc-helper.py insert DOC_OR_URL --index INDEX --text TEXT [--dry-run]
./gdoc-helper.py delete-range DOC_OR_URL --start START --end END [--dry-run]
./gdoc-helper.py set-text DOC_OR_URL --text TEXT [--dry-run]
```

For long text, pass `-` to read from stdin:

```bash
printf 'A new paragraph.\n' | ./gdoc-helper.py append DOC_ID --tab-id t.0 --text -
```

`insert`, `delete-range`, and `set-text` use Google Docs UTF-16 indexes. Use `read --format json` or `list-tabs` to inspect tab end indexes before editing.

## Protocol Notes

The helper reads with `documents.get` and `includeTabsContent=true`, then extracts text from paragraphs, tables, and tables of contents. It edits with `documents.batchUpdate` requests:

- `replaceAllText` for `replace`
- `insertText` with `endOfSegmentLocation` for `append`
- `insertText` with `location.index` for `insert`
- `deleteContentRange` for `delete-range`
- delete plus insert for `set-text`

When a tab ID is known, write requests include the tab ID so edits are scoped to the intended tab.
