"""Tests for reading the user lists that commands take as input."""

import codecs

import pytest

from tests.fake_auth0 import FakeAuth0, make_user


def test_path_with_parent_folder_is_read(cli, monkeypatch):
    cli.auth0 = FakeAuth0(make_user("auth0|1"))
    cli.write("u.txt", "auth0|1")
    (cli.path / "sub").mkdir()
    monkeypatch.chdir(cli.path / "sub")

    result = cli.run("users", "delete", "../u.txt")

    assert result.exit_code == 0, result.output
    assert cli.auth0.users == {}


def test_unreadable_input_file_stops_with_an_error(cli):
    (cli.path / "u.txt").write_bytes(b"auth0|1\n\xff\xfe\n")

    result = cli.run("users", "delete", "u.txt")

    assert result.exit_code == 1
    assert "encoding" in result.output
    assert cli.auth0.calls == []


@pytest.mark.parametrize("operation", ["block", "delete"])
def test_byte_order_mark_does_not_hide_the_first_user(cli, operation):
    cli.auth0 = FakeAuth0(make_user("auth0|1"), make_user("auth0|2"))
    (cli.path / "u.txt").write_bytes(codecs.BOM_UTF8 + b"auth0|1\r\nauth0|2\r\n")

    result = cli.run("users", operation, "u.txt")

    assert result.exit_code == 0, result.output
    untouched = [u for u in cli.auth0.users.values() if not u.get("blocked")]
    assert untouched == []
