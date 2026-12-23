"""End-to-end tests for password rotation, as a command and as a flag."""

import json

import pytest

from tests.fake_auth0 import FakeAuth0, make_user


def _db_user(user_id, **fields):
    """A user with a password, in a database connection called "Users"."""
    user = make_user(user_id, **fields)
    user["identities"][0]["connection"] = "Users"
    return user


def _results(cli):
    (path,) = (cli.path / ".checkpoints").glob("*.json")
    return json.loads(path.read_text())["results"]


def _refuse_passwords(cli, *user_ids):
    """Answer 400 when the password of one of these users is changed."""
    request = cli.auth0.request
    paths = {f"/api/v2/users/{user_id}" for user_id in user_ids}

    def refuse(method, url, params=None, json=None, **kwargs):
        refused = json and "password" in json
        cli.auth0.intercept = lambda _method, path, _params: (
            400 if refused and path in paths else None
        )
        return request(method, url, params=params, json=json, **kwargs)

    cli.auth0.request = refuse


class TestRotatePasswordCommand:
    def test_each_user_gets_their_own_new_password(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"), _db_user("auth0|2"))
        cli.write("u.txt", "auth0|1", "2@example.com")

        result = cli.run("users", "rotate-password", "u.txt")

        assert result.exit_code == 0, result.output
        bodies = [body for _, body in cli.auth0.bodies]
        assert [body["connection"] for body in bodies] == ["Users", "Users"]
        passwords = {body["password"] for body in bodies}
        assert len(passwords) == 2
        assert all(len(password) >= 16 for password in passwords)
        assert "Total users processed: 2" in result.stdout

    def test_nothing_but_the_password_changes(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"))
        cli.auth0.sessions = {"auth0|1": ["s1"]}
        cli.write("u.txt", "auth0|1")

        cli.run("users", "rotate-password", "u.txt")

        assert cli.auth0.called("PATCH") == ["/api/v2/users/auth0|1"]
        assert cli.auth0.called("DELETE") == []
        assert cli.auth0.sessions == {"auth0|1": ["s1"]}

    def test_new_passwords_are_never_shown_or_saved(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"))
        cli.write("u.txt", "auth0|1")

        result = cli.run("-vv", "users", "rotate-password", "u.txt")

        assert result.exit_code == 0, result.output
        password = cli.auth0.bodies[0][1]["password"]
        assert password not in result.output
        for path in (cli.path / ".checkpoints").iterdir():
            assert password not in path.read_text()

    def test_user_without_a_password_is_skipped_and_listed(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"), make_user("facebook|2"))
        cli.write("u.txt", "auth0|1", "facebook|2")

        result = cli.run("users", "rotate-password", "u.txt")

        assert result.exit_code == 0, result.output
        assert _results(cli)["users_without_database"] == ["facebook|2"]
        assert _results(cli)["failed_users"] == []
        assert "Total users processed: 1" in result.stdout
        assert "Total users skipped: 1" in result.stdout
        assert "facebook|2" in result.stdout

    def test_failed_rotation_goes_to_the_retry_file(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"), _db_user("auth0|2"))
        _refuse_passwords(cli, "auth0|1")
        cli.write("u.txt", "auth0|1", "auth0|2")

        result = cli.run("users", "rotate-password", "u.txt")

        assert result.exit_code == 1
        assert _results(cli)["failed_users"] == ["auth0|1"]
        (retry_file,) = cli.path.glob("failed_rotate-password_*.txt")
        assert retry_file.read_text() == "auth0|1\n"

    @pytest.mark.parametrize("status", [404, 500])
    def test_failed_lookup_is_not_reported_as_a_user_without_a_password(
        self, cli, status
    ):
        cli.auth0.intercept = lambda *_: status
        cli.write("u.txt", "auth0|1")

        result = cli.run("users", "rotate-password", "u.txt")

        assert result.exit_code == 1
        assert _results(cli)["failed_users"] == ["auth0|1"]
        assert _results(cli)["users_without_database"] == []

    def test_dry_run_changes_nothing_and_shows_who_is_skipped(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"), make_user("facebook|2"))
        cli.write("u.txt", "auth0|1", "facebook|2")

        result = cli.run("users", "rotate-password", "u.txt", "--dry-run", answer="n\n")

        assert result.exit_code == 0, result.output
        shown = " ".join(result.stdout.split())
        assert "Would process: 1" in shown
        assert "Would skip: 1" in shown
        assert "No password, will be skipped" in shown
        assert cli.auth0.bodies == []

    @pytest.mark.parametrize(("answer", "changed"), [("rotate\n", 1), ("y\n", 0)])
    def test_prod_needs_the_typed_word(self, cli, answer, changed):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"))
        cli.write("u.txt", "auth0|1")

        result = cli.run("users", "rotate-password", "u.txt", "prod", answer=answer)

        assert result.exit_code == 0, result.output
        assert len(cli.auth0.bodies) == changed

    def test_stopped_run_can_be_listed_and_resumed(self, cli):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"), _db_user("auth0|2"))
        cli.write("u.txt", "auth0|1", "auth0|2")
        cli.auth0.intercept = lambda method, path, _: (
            401 if path.endswith("auth0|2") else None
        )
        assert cli.run("users", "rotate-password", "u.txt").exit_code == 1
        cli.auth0.intercept = lambda *_: None
        (path,) = (cli.path / ".checkpoints").glob("*.json")

        listed = cli.run(
            "checkpoint", "list", "--operation-type", "batch-rotate-password"
        )
        result = cli.run("checkpoint", "resume", path.stem)

        assert "Available Checkpoints" in listed.stdout
        assert result.exit_code == 0, result.output
        assert [path for path, _ in cli.auth0.bodies] == [
            "/api/v2/users/auth0|1",
            "/api/v2/users/auth0|2",
        ]


class TestRotatePasswordFlag:
    @pytest.mark.parametrize("command", ["block", "revoke-grants-only"])
    def test_failed_rotation_is_reported(self, cli, command):
        cli.auth0 = FakeAuth0(_db_user("auth0|1"), _db_user("auth0|2"))
        _refuse_passwords(cli, "auth0|1")
        cli.write("u.txt", "auth0|1", "auth0|2")

        result = cli.run("users", command, "u.txt", "--rotate-password")

        assert result.exit_code == 1
        results = _results(cli)
        assert results["rotation_failed_users"] == ["auth0|1"]
        assert results["failed_users"] == []
        assert results["processed_count"] == 2
        (retry_file,) = cli.path.glob("failed_*.txt")
        assert retry_file.read_text() == "auth0|1\n"

    def test_user_who_failed_twice_is_once_in_the_retry_file(self, cli):
        cli.auth0.intercept = lambda *_: 500
        cli.write("u.txt", "auth0|1")

        cli.run("users", "block", "u.txt", "--rotate-password")

        (retry_file,) = cli.path.glob("failed_*.txt")
        assert retry_file.read_text() == "auth0|1\n"

    def test_social_user_is_blocked_without_a_failure(self, cli):
        cli.auth0 = FakeAuth0(make_user("facebook|1"))
        cli.write("u.txt", "facebook|1")

        result = cli.run("users", "block", "u.txt", "--rotate-password")

        assert result.exit_code == 0, result.output
        assert cli.auth0.users["facebook|1"]["blocked"] is True
        assert _results(cli)["users_without_database"] == ["facebook|1"]
        assert "facebook|1" in result.stdout
