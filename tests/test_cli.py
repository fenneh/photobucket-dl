"""Offline unit tests for photobucket_dl.cli and __main__."""

from __future__ import annotations

import base64
import json
import runpy
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from photobucket_dl import cli
from photobucket_dl.client import Album, AuthError, Bucket, GraphQLError


def _make_jwt(payload: object) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode()
    body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"{header}.{body}.sig"


def test_decode_jwt_unverified_validation() -> None:
    tok = _make_jwt({"sub": "u1", "exp": 9999999999})
    assert cli.decode_jwt_unverified(tok) == {"sub": "u1", "exp": 9999999999}

    with pytest.raises(ValueError, match="not a JWT"):
        cli.decode_jwt_unverified("only.two")
    with pytest.raises(ValueError, match="not a JWT"):
        cli.decode_jwt_unverified("a..c")
    with pytest.raises(ValueError, match="JSON object"):
        cli.decode_jwt_unverified(_make_jwt(["not", "an", "object"]))


def test_resolve_auth_errors_and_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    valid_jwt = _make_jwt({"sub": "user-123", "exp": int(time.time()) + 3600})
    expired_jwt = _make_jwt({"sub": "user-123", "exp": int(time.time()) - 60})
    no_sub_jwt = _make_jwt({"exp": int(time.time()) + 3600})

    cookie_file = tmp_path / "auth.txt"
    cookie_file.write_text(valid_jwt + "\n", encoding="utf-8")

    # --cookie-file works
    args = cli.build_parser().parse_args(["--cookie-file", str(cookie_file)])
    assert cli.resolve_auth(args) == (valid_jwt, "user-123")

    # Missing --cookie-file exits cleanly without traceback
    args_missing = cli.build_parser().parse_args(["--cookie-file", str(tmp_path / "nope.txt")])
    with pytest.raises(SystemExit) as exc:
        cli.resolve_auth(args_missing)
    assert "could not read cookie file" in str(exc.value)

    # Expired cookie exits cleanly
    args_exp = cli.build_parser().parse_args(["--cookie", expired_jwt])
    with pytest.raises(SystemExit) as exc:
        cli.resolve_auth(args_exp)
    assert "auth cookie expired" in str(exc.value)

    # Missing sub/user_id exits cleanly
    args_nosub = cli.build_parser().parse_args(["--cookie", no_sub_jwt])
    with pytest.raises(SystemExit) as exc:
        cli.resolve_auth(args_nosub)
    assert "sub" in str(exc.value)

    # Missing auth exits with code 2
    monkeypatch.delenv("PHOTOBUCKET_AUTH", raising=False)
    monkeypatch.setattr(cli, "try_browser_cookie", lambda: None)
    args_none = cli.build_parser().parse_args([])
    with pytest.raises(SystemExit) as exc:
        cli.resolve_auth(args_none)
    assert exc.value.code == 2


def test_safe_name_edge_cases() -> None:
    assert cli.safe_name("hello/world:test*.jpg") == "hello_world_test_.jpg"
    assert cli.safe_name("") == "_"
    assert cli.safe_name("...") == "_"
    assert cli.safe_name("  a . ") == "a"
    assert cli.safe_name("." * 125 + "foo") == "_"

    # Truncation strips trailing dot/space left at boundary.
    long_dot = "a" * 119 + ".jpg"
    assert cli.safe_name(long_dot) == "a" * 119

    # Windows reserved device names are prefixed, normal words are not.
    assert cli.safe_name("CON") == "_CON"
    assert cli.safe_name("nul.jpg") == "_nul.jpg"
    assert cli.safe_name("COM1") == "_COM1"
    assert cli.safe_name("control.jpg") == "control.jpg"


def test_album_path_nested_and_cycle_safe() -> None:
    root = Album(id="a1", title="Trips", parent_id=None, bucket_id="b1", sub_album_count=1)
    child = Album(id="a2", title="Rome", parent_id="a1", bucket_id="b1", sub_album_count=0)
    assert cli.album_path({"a1": root, "a2": child}, child) == "Trips/Rome"

    # Self-parented album must not loop infinitely.
    self_loop = Album(id="s1", title="Loop", parent_id="s1", bucket_id="b1", sub_album_count=1)
    assert cli.album_path({"s1": self_loop}, self_loop) == "Loop"

    # Two-node cycle must terminate.
    c1 = Album(id="c1", title="One", parent_id="c2", bucket_id="b1", sub_album_count=1)
    c2 = Album(id="c2", title="Two", parent_id="c1", bucket_id="b1", sub_album_count=1)
    assert cli.album_path({"c1": c1, "c2": c2}, c1) == "Two/One"


def test_pick_filename_and_extension_sanitization() -> None:
    assert (
        cli.pick_filename({"id": "m1", "originalFilename": "orig.jpg", "filename": "f.jpg"}, None)
        == "orig.jpg"
    )
    assert (
        cli.pick_filename({"id": "m1", "title": "sunset"}, "https://s3.example/abc/123.JPEG?sig=1")
        == "sunset.JPEG"
    )
    # Unsafe or non-alphanumeric extensions from URL are ignored.
    assert (
        cli.pick_filename({"id": "m1", "title": "sunset"}, "https://s3.example/abc/file.a*b")
        == "sunset"
    )
    assert (
        cli.pick_filename({"id": "m1", "title": "a" * 120}, "https://s3.example/x.jpg")
        == "a" * 116 + ".jpg"
    )


def test_enumerate_bucket_propagates_auth_error_and_continues_on_graphql_error() -> None:
    client = MagicMock()
    client.list_albums.return_value = [
        Album(id="a1", title="Broken", parent_id=None, bucket_id="b1", sub_album_count=0),
        Album(id="a2", title="Good", parent_id=None, bucket_id="b1", sub_album_count=0),
    ]

    # AuthError on root listing must propagate.
    client.list_media.side_effect = AuthError("expired")
    with pytest.raises(AuthError):
        cli.enumerate_bucket(client, "b1", lambda _msg: None)

    # AuthError on sub-album listing must propagate.
    client.list_media.side_effect = [
        [{"id": "m1"}],
        AuthError("expired mid-walk"),
    ]
    with pytest.raises(AuthError):
        cli.enumerate_bucket(client, "b1", lambda _msg: None)

    # Non-auth GraphQLError on one album is logged and remaining albums still enumerate.
    client.list_media.side_effect = [
        [{"id": "m1"}],
        GraphQLError("boom"),
        [{"id": "m2"}],
    ]
    logs: list[str] = []
    media, _albums = cli.enumerate_bucket(client, "b1", logs.append)
    assert [m["id"] for m in media] == ["m1", "m2"]
    assert any("ERROR boom" in line for line in logs)


def test_dedupe_media_prefers_album_path() -> None:
    deduped = cli.dedupe_media(
        [
            {"id": "m1", "_album_path": ""},
            {"id": "m1", "_album_path": "Vacation"},
            {"id": "m2", "_album_path": ""},
        ]
    )
    assert deduped["m1"]["_album_path"] == "Vacation"
    assert deduped["m2"]["_album_path"] == ""


def test_run_download_disambiguates_colliding_filenames_and_writes_manifest(
    tmp_path: Path,
) -> None:
    client = MagicMock()
    client.list_buckets.return_value = [
        Bucket(id="b1", title="My Bucket", bucket_type="DEFAULT", total_media=3)
    ]
    client.list_albums.return_value = []
    client.list_media.return_value = [
        {"id": "id1", "originalFilename": "IMG_0001.JPG", "fileSize": 10},
        {"id": "id2", "originalFilename": "img_0001.jpg", "fileSize": 12},
        {"id": "id3", "originalFilename": "unique.png", "fileSize": 8},
    ]
    client.fetch_signed_urls.return_value = {
        "id1": "https://s3/1",
        "id2": "https://s3/2",
        "id3": "https://s3/3",
    }

    downloaded: dict[str, Path] = {}

    def fake_download(url: str, target: Path, _sz: int | None) -> str:
        downloaded[url] = target
        return "ok"

    client.download.side_effect = fake_download

    rc = cli.run_download(client, "user-1", tmp_path, workers=2, verbose=False)
    assert rc == 0
    assert downloaded["https://s3/1"].name == "IMG_0001_id1.JPG"
    assert downloaded["https://s3/2"].name == "img_0001_id2.jpg"
    assert downloaded["https://s3/3"].name == "unique.png"

    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == {
        "user_id": "user-1",
        "buckets": [{"id": "b1", "title": "My Bucket", "media_count": 3}],
    }


def test_workers_argument_validation() -> None:
    parser = cli.build_parser()
    assert parser.parse_args(["-j", "1"]).workers == 1
    for bad in ("0", "-2", "abc"):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(["-j", bad])
        assert exc.value.code == 2


def test_main_returns_2_on_auth_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    valid_jwt = _make_jwt({"sub": "u1", "exp": int(time.time()) + 3600})
    with patch("photobucket_dl.cli.run_download", side_effect=AuthError("expired")):
        rc = cli.main(["--cookie", valid_jwt, "-o", str(tmp_path)])
    assert rc == 2
    assert "authentication failed" in capsys.readouterr().err


def test_python_m_propagates_main_return_code(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "main", lambda: 2)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("photobucket_dl", run_name="__main__")
    assert exc.value.code == 2
