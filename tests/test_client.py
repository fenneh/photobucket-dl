"""Offline unit tests for photobucket_dl.client."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from photobucket_dl.client import AuthError, Client, GraphQLError


def _mock_response(
    status_code: int = 200,
    json_data: object = None,
    text: str = "",
    chunks: list[bytes] | None = None,
    headers: dict[str, str] | None = None,
    json_error: Exception | None = None,
) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text
    resp.headers = headers if headers is not None else {}
    if json_error is not None:
        resp.json.side_effect = json_error
    else:
        resp.json.return_value = json_data
    resp.iter_content.return_value = iter(chunks or [])
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = None
    return resp


def test_separate_sessions_and_context_manager() -> None:
    client = Client("fake.jwt.token")
    assert client.session is not client.s3
    assert client.session.headers["authorization"] == "fake.jwt.token"
    assert client.session.headers["Origin"] == "https://app.photobucket.com"
    assert client.session.headers["Referer"] == "https://app.photobucket.com/"
    assert "User-Agent" in client.s3.headers
    for forbidden in ("authorization", "Origin", "Referer"):
        assert forbidden not in client.s3.headers

    client.session.close = MagicMock()
    client.s3.close = MagicMock()
    with client as c:
        assert c is client
    client.session.close.assert_called_once()
    client.s3.close.assert_called_once()


@pytest.mark.parametrize("status_code", [401, 403])
def test_gql_http_auth_errors(status_code: int) -> None:
    client = Client("tok")
    client.session.post = MagicMock(return_value=_mock_response(status_code=status_code))
    with pytest.raises(AuthError):
        client.gql("query {}", {}, "TestOp")


@pytest.mark.parametrize(
    "errors",
    [
        [{"extensions": {"code": "UNAUTHENTICATED"}, "message": "nope"}],
        [{"extensions": {"code": "FORBIDDEN"}, "message": "nope"}],
        [{"message": "Unauthenticated request"}],
        [{"message": "User is Unauthenticed"}],
    ],
)
def test_gql_payload_auth_errors(errors: list[dict]) -> None:
    client = Client("tok")
    client.session.post = MagicMock(return_value=_mock_response(200, {"errors": errors}))
    with pytest.raises(AuthError):
        client.gql("query {}", {}, "TestOp")


def test_gql_retries_on_transient_http_and_network_errors() -> None:
    client = Client("tok")
    client.session.post = MagicMock(
        side_effect=[
            requests.ConnectionError("reset"),
            _mock_response(503, text="unavailable"),
            _mock_response(429, text="slow down"),
            _mock_response(200, {"data": {"ok": True}}),
        ]
    )
    with patch("photobucket_dl.client.time.sleep") as sleep_mock:
        res = client.gql("query {}", {}, "TestOp")
    assert res == {"ok": True}
    assert [c.args[0] for c in sleep_mock.call_args_list] == [1, 2, 4]


def test_gql_exhausted_does_not_sleep_after_final_attempt() -> None:
    client = Client("tok")
    client.session.post = MagicMock(return_value=_mock_response(502, text="bad gateway"))
    with (
        patch("photobucket_dl.client.time.sleep") as sleep_mock,
        pytest.raises(GraphQLError, match="retries exhausted"),
    ):
        client.gql("query {}", {}, "TestOp")
    assert client.session.post.call_count == 5
    assert sleep_mock.call_count == 4


def test_gql_malformed_200_responses_raise_graphql_error() -> None:
    client = Client("tok")

    client.session.post = MagicMock(
        return_value=_mock_response(200, text="<html>err</html>", json_error=ValueError("bad json"))
    )
    with pytest.raises(GraphQLError, match="invalid JSON"):
        client.gql("query {}", {}, "TestOp")

    client.session.post = MagicMock(
        return_value=_mock_response(200, json_data=["not", "a", "dict"])
    )
    with pytest.raises(GraphQLError, match="unexpected JSON"):
        client.gql("query {}", {}, "TestOp")

    client.session.post = MagicMock(return_value=_mock_response(200, json_data={"data": None}))
    with pytest.raises(GraphQLError, match="missing data"):
        client.gql("query {}", {}, "TestOp")

    client.session.post = MagicMock(return_value=_mock_response(200, json_data={"errors": ["raw"]}))
    with pytest.raises(GraphQLError, match="raw"):
        client.gql("query {}", {}, "TestOp")


def test_list_buckets_pagination_and_repeat_token_guard() -> None:
    client = Client("tok")
    client.gql = MagicMock(
        side_effect=[
            {
                "bucketsByUserId": {
                    "items": [{"id": "b1", "title": "Main", "counters": {"totalMedia": 3}}],
                    "nextToken": "t1",
                }
            },
            {
                "bucketsByUserId": {
                    "items": [None, {"id": "b2", "title": None, "counters": None}],
                    "nextToken": "t1",
                }
            },
        ]
    )
    buckets = client.list_buckets("u1")
    assert [b.id for b in buckets] == ["b1", "b2"]
    assert buckets[0].total_media == 3
    assert buckets[1].title == ""
    assert buckets[1].total_media == 0
    assert client.gql.call_count == 2


def test_list_albums_bfs_and_repeat_token_guard() -> None:
    client = Client("tok")
    client.gql = MagicMock(
        side_effect=[
            {
                "bucketAlbums": {
                    "items": [
                        {"id": "a1", "title": "Trips", "parentId": None, "subAlbumCount": 1},
                        {"id": "a1", "title": "Dup", "parentId": None, "subAlbumCount": 1},
                    ],
                    "nextToken": "loop",
                }
            },
            {"bucketAlbums": {"items": [], "nextToken": "loop"}},
            {
                "bucketAlbums": {
                    "items": [{"id": "a2", "title": "Italy", "parentId": "a1", "subAlbumCount": 0}],
                    "nextToken": None,
                }
            },
        ]
    )
    albums = client.list_albums("b1")
    assert [a.id for a in albums] == ["a1", "a2"]
    assert albums[1].parent_id == "a1"


def test_list_media_handles_none_and_repeat_token() -> None:
    client = Client("tok")
    client.gql = MagicMock(
        side_effect=[
            {"bucketMediaByAlbumId": {"items": [{"id": "m1"}, None], "nextToken": "tok"}},
            {"bucketMediaByAlbumId": {"items": [{"id": "m2"}], "nextToken": "tok"}},
        ]
    )
    items = client.list_media("b1", None)
    assert [m["id"] for m in items] == ["m1", "m2"]


def test_fetch_signed_urls_batches_by_50() -> None:
    client = Client("tok")
    ids = [f"m{i}" for i in range(75)]
    client.gql = MagicMock(
        side_effect=[
            {
                "bucketMediaByIds": [
                    {"id": mid, "signedUrl": f"https://s3/{mid}"} for mid in ids[:50]
                ]
            },
            {
                "bucketMediaByIds": [
                    None,
                    {"id": "m50", "signedUrl": None},
                    {"id": "m51", "signedUrl": "https://s3/m51"},
                ]
            },
        ]
    )
    urls = client.fetch_signed_urls("b1", ids)
    assert client.gql.call_count == 2
    assert len(client.gql.call_args_list[0].args[1]["mediaIds"]) == 50
    assert len(client.gql.call_args_list[1].args[1]["mediaIds"]) == 25
    assert urls["m0"] == "https://s3/m0"
    assert "m50" not in urls
    assert urls["m51"] == "https://s3/m51"


def test_download_skip_and_redownload_rules(tmp_path: Path) -> None:
    client = Client("tok")
    target = tmp_path / "photo.jpg"
    target.write_bytes(b"12345")

    client.s3.get = MagicMock()
    assert client.download("https://s3/photo.jpg", target, expected_size=5) == "skip"
    assert client.download("https://s3/photo.jpg", target, expected_size=None) == "skip"
    client.s3.get.assert_not_called()

    # Size mismatch triggers re-download.
    client.s3.get = MagicMock(
        return_value=_mock_response(200, chunks=[b"1234567"], headers={"Content-Length": "7"})
    )
    assert client.download("https://s3/photo.jpg", target, expected_size=7) == "ok"
    assert target.read_bytes() == b"1234567"

    # Zero-byte file triggers re-download even when expected_size is None.
    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    client.s3.get = MagicMock(return_value=_mock_response(200, chunks=[b"abc"]))
    assert client.download("https://s3/empty.jpg", empty, expected_size=None) == "ok"
    assert empty.read_bytes() == b"abc"


def test_download_detects_truncation_and_retries(tmp_path: Path) -> None:
    client = Client("tok")
    target = tmp_path / "img.jpg"
    client.s3.get = MagicMock(
        side_effect=[
            _mock_response(200, chunks=[b"part"], headers={"Content-Length": "10"}),
            _mock_response(200, chunks=[b"0123456789"], headers={"Content-Length": "10"}),
        ]
    )
    with patch("photobucket_dl.client.time.sleep") as sleep_mock:
        assert client.download("https://s3/img.jpg", target) == "ok"
    assert target.read_bytes() == b"0123456789"
    assert not Path(f"{target}.part").exists()
    sleep_mock.assert_called_once_with(1)


def test_download_retries_503_and_cleans_part_on_interrupt(tmp_path: Path) -> None:
    client = Client("tok")
    target = tmp_path / "noext"
    client.s3.get = MagicMock(
        side_effect=[
            _mock_response(503, text="slow down"),
            _mock_response(200, chunks=[b"ok"]),
        ]
    )
    with patch("photobucket_dl.client.time.sleep"):
        assert client.download("https://s3/noext", target) == "ok"
    assert target.read_bytes() == b"ok"

    # KeyboardInterrupt cleans up .part file and re-raises.
    target2 = tmp_path / "interrupted.jpg"

    def _interrupting_chunks(_chunk_size: int):
        yield b"partial"
        raise KeyboardInterrupt

    resp = _mock_response(200)
    resp.iter_content.side_effect = _interrupting_chunks
    client.s3.get = MagicMock(return_value=resp)
    with pytest.raises(KeyboardInterrupt):
        client.download("https://s3/interrupted.jpg", target2)
    assert not target2.exists()
    assert not Path(f"{target2}.part").exists()


def test_download_403_does_not_retry(tmp_path: Path) -> None:
    client = Client("tok")
    target = tmp_path / "forbidden.jpg"
    client.s3.get = MagicMock(return_value=_mock_response(403, text="AccessDenied"))
    with pytest.raises(GraphQLError, match="HTTP 403"):
        client.download("https://s3/forbidden.jpg", target)
    assert client.s3.get.call_count == 1
    assert not target.exists()
    assert not Path(f"{target}.part").exists()
