"""Tests for an access token that expires during a run."""

import json

from tests.fake_auth0 import FakeAuth0, make_user


def _checkpoint(cli):
    files = list((cli.path / ".checkpoints").glob("*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text())


def test_expired_token_is_renewed_and_the_request_repeated(cli):
    cli.auth0 = FakeAuth0(make_user("auth0|1"), make_user("auth0|2"))
    cli.write("u.txt", "auth0|1", "auth0|2")
    seen = []

    def expire_first_token(method, path, params):
        seen.append(path)
        return 401 if len(seen) == 1 else None

    cli.auth0.intercept = expire_first_token
    result = cli.run("users", "delete", "u.txt")

    assert result.exit_code == 0, result.output
    assert cli.auth0.users == {}
    assert len(cli.tokens) == 2


def test_run_stops_resumable_when_a_new_token_does_not_help(cli):
    users = [f"auth0|{n}" for n in range(1, 6)]
    cli.auth0 = FakeAuth0(*(make_user(user_id) for user_id in users))
    cli.write("u.txt", *users)
    # Users 1 and 2 are deleted, then every token is refused
    cli.auth0.intercept = lambda *_: 401 if len(cli.auth0.users) == 3 else None

    result = cli.run("users", "delete", "u.txt")

    assert result.exit_code == 1
    saved = _checkpoint(cli)
    assert saved["status"] == "failed"
    assert saved["processed_items"] == ["auth0|1", "auth0|2"]
    assert saved["remaining_items"] == ["auth0|3", "auth0|4", "auth0|5"]
    assert saved["results"]["failed_users"] == []

    cli.auth0.intercept = lambda *_: None
    resumed = cli.run("checkpoint", "resume", saved["checkpoint_id"])
    assert resumed.exit_code == 0, resumed.output
    assert cli.auth0.users == {}
