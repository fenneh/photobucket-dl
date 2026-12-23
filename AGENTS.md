# AGENTS.md

Guide for coding agents working in the `photobucket-dl` repository.
For CLI usage and external API documentation, see `llms.txt`.

## Dev commands

```bash
pip install -e .                  # editable install (core: requests only)
pip install -e '.[browser]'       # include optional browser-cookie3 extra
python -m photobucket_dl --help   # run CLI directly from source
pytest                            # run offline unit tests in tests/
ruff check .                      # lint (ruff is configured in pyproject.toml, install separately)
ruff format --check .             # format check
uv build                          # build wheel/sdist via hatchling
```

Keep all tests under `tests/` completely offline (mock `requests.Session` or `Client`); never make live requests against `app.photobucket.com`. There is currently no `.github/workflows/` CI configuration in this repository.

## Repository layout

```text
photobucket_dl/
  __init__.py          # __version__
  __main__.py          # `python -m photobucket_dl` entrypoint
  cli.py               # argparse CLI, JWT decode, browser cookie lookup, album walk, ThreadPoolExecutor runner
  client.py            # GraphQL Client, S3 downloader, Bucket/Album/Media dataclasses, AuthError/GraphQLError
  queries.py           # GraphQL query strings lifted from app.photobucket.com's JS bundle
pyproject.toml         # hatchling build config, dependencies, [tool.ruff]
LICENSE                # MIT license
README.md              # Human-facing overview and usage guide
AGENTS.md              # This file
llms.txt               # Dense CLI + Python API reference
```

## Critical invariants

1. **Separate HTTP sessions for GraphQL vs S3 (`client.py`)**:
   - `Client.session` carries `authorization`, `Origin`, `Referer`, and Apollo client headers required by `https://app.photobucket.com/api/graphql/v2`.
   - `Client.s3` intentionally sends only `User-Agent`. S3 presigned URLs reject requests carrying Photobucket `Origin`, `Referer`, or `authorization` headers. Do not merge these sessions.
2. **Download originals via `signedUrl`, never `imageUrl` (`client.py`, `queries.py`)**:
   - `imageUrl` on `BucketMediaByAlbumId` points to a silently recompressed CDN copy. Always fetch presigned S3 URLs via `Client.fetch_signed_urls()` (`BucketMediaByIds`, batched 50 IDs per request) and download from `signedUrl`.
3. **Auth error detection including Photobucket's typo (`client.py`)**:
   - `Client.gql()` raises `AuthError` on HTTP 401/403, GraphQL extension codes `UNAUTHENTICATED`/`FORBIDDEN`, and error messages containing either `"Unauthenticated"` or `"Unauthenticed"` (Photobucket's backend actually returns the misspelled `"Unauthenticed"`). Keep both spellings.
   - Retry loop in `Client.gql()` retries 5 times with `2 ** attempt` backoff on HTTP 429, 500, 502, 503, and 504.
4. **Atomic downloads and resume checks (`client.py`)**:
   - `Client.download()` skips when `target.exists()` and `st_size > 0` and (`expected_size is None` or `st_size == expected_size`).
   - Streams into `<target>.part` in 64 KiB chunks, renames via `tmp.replace(target)` on success, and unlinks `.part` on any `BaseException` (including `KeyboardInterrupt`). Keep this cleanup intact.
5. **Root + album walk and deduplication (`cli.py`)**:
   - `BucketMediaByAlbumId` with `albumId=None` returns everything in the bucket, including media belonging to sub-albums.
   - `enumerate_bucket()` fetches root (`_album_path = ""`) and then every album discovered by `list_albums()` BFS. `dedupe_media()` prefers records with a non-empty `_album_path` over root records so album items land in their album folders instead of `_root/`.
6. **Unverified JWT parsing and secret hygiene (`cli.py`)**:
   - `decode_jwt_unverified()` only reads `exp` (fail-fast expiry check) and `sub`/`user_id` (`userId` for `BucketsByUserId`). Signature verification is the server's job.
   - Never print the raw JWT to stdout/stderr or write it into `manifest.json`.
7. **Lazy optional dependency (`cli.py`, `pyproject.toml`)**:
   - Keep `import browser_cookie3` lazy inside `try_browser_cookie()` so the base install only requires `requests>=2.31`.
8. **Cross-platform filename sanitization (`cli.py`)**:
   - `safe_name()` replaces `[<>:"/\\|?*\x00-\x1f]` with `_`, strips whitespace and trailing dots, truncates to 120 chars, and falls back to `_`. Preserve this so Windows/macOS/Linux paths all work.

## Known quirks

- `Media` dataclass is defined in `client.py`, but `Client.list_media()` currently returns raw GraphQL `dict` items rather than `Media` instances.
- `run_download()` shares a single `Client` (and its `self.s3` `requests.Session`) across `ThreadPoolExecutor` worker threads.
- `manifest.json` currently writes only `{"user_id": ..., "buckets": [{"id", "title", "media_count"}]}` (summary metadata, not per-item records).

## Style & conventions

- Python 3.10+, `from __future__ import annotations`.
- Ruff config in `pyproject.toml`: `line-length = 100`, `target-version = "py310"`.
- Flat package layout (`photobucket_dl/` at repo root, built via `[tool.hatch.build.targets.wheel]`).
- Releases: bump `version` in `pyproject.toml` and `__version__` in `photobucket_dl/__init__.py` together.
