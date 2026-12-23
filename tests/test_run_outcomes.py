"""End-to-end tests for what a bulk run changes, reports and exits with."""

import csv
import json

import pytest

from tests.fake_auth0 import FakeAuth0, FakeResponse, make_user


def _saved(cli):
    """The only checkpoint file of a run, as a dict."""
    files = list((cli.path / ".checkpoints").glob("*.json"))
    assert len(files) == 1
    return json.loads(files[0].read_text())


def _csv_rows(cli):
    """Header and rows of the only CSV file a run wrote."""
    files = list(cli.path.glob("*.csv"))
    assert len(files) == 1
    with files[0].open(newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


def _retry_lines(cli):
    files = list(cli.path.glob("failed_*.txt"))
    assert len(files) == 1
    return files[0].read_text().split()


class TestUserOperations:
    def test_failed_email_lookup_is_a_failure_not_a_missing_user(self, cli):
        cli.write("u.txt", "a@example.com")
        cli.auth0.intercept = lambda *_: 500

        result = cli.run("users", "delete", "u.txt")

        assert result.exit_code == 1
        results = _saved(cli)["results"]
        assert results["failed_users"] == ["a@example.com"]
        assert results["not_found_users"] == []
        assert _retry_lines(cli) == ["a@example.com"]

    def test_missing_user_is_reported_without_failing_the_run(self, cli):
        cli.write("u.txt", "gone@example.com")

        result = cli.run("users", "delete", "u.txt")

        assert result.exit_code == 0
        assert "gone@example.com" in result.stdout

    def test_email_with_capitals_finds_the_lower_case_account(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", email="jane@example.com"))
        cli.write("u.txt", "Jane@Example.COM")

        result = cli.run("users", "delete", "u.txt")

        assert result.exit_code == 0, result.output
        assert cli.auth0.users == {}

    def test_email_matching_accounts_in_both_forms_is_ambiguous(self, cli):
        cli.auth0 = FakeAuth0(
            make_user("auth0|1", email="jane@example.com"),
            make_user("oidc|2", email="Jane@Example.COM"),
        )
        cli.write("u.txt", "Jane@Example.COM")

        result = cli.run("users", "delete", "u.txt")

        assert set(cli.auth0.users) == {"auth0|1", "oidc|2"}
        assert "auth0|1" in result.stdout
        assert "oidc|2" in result.stdout

    def test_repeated_line_is_processed_once(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.write("u.txt", "auth0|1", "auth0|1")

        result = cli.run("users", "delete", "u.txt")

        assert result.exit_code == 0, result.output
        assert _saved(cli)["results"]["failed_users"] == []

    def test_failed_users_give_a_non_zero_exit_code(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"), make_user("auth0|2"))
        cli.write("u.txt", "auth0|1", "auth0|2")
        cli.auth0.intercept = lambda method, path, _: (
            500 if (method, path) == ("DELETE", "/api/v2/users/auth0|1") else None
        )

        result = cli.run("users", "delete", "u.txt")

        assert result.exit_code == 1
        assert _saved(cli)["status"] == "completed"
        assert _retry_lines(cli) == ["auth0|1"]

    def test_summary_is_shown_without_verbose(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.write("u.txt", "auth0|1", "not-a-user-id")

        result = cli.run("users", "delete", "u.txt")

        assert "Total users processed: 1" in result.stdout
        assert "Total users skipped: 1" in result.stdout
        assert "not-a-user-id" in result.stdout


class TestLockOutBeforeRevoke:
    """A session opened during the run must not survive it."""

    @staticmethod
    def _log_in_until_locked_out(cli, is_locked_out):
        """The attacker opens a session after each request, while they still can."""
        user = cli.auth0.users["auth0|1"]

        def attack(method, path, params):
            if not is_locked_out(user):
                cli.auth0.sessions["auth0|1"] = ["stolen"]
            return None

        cli.auth0.intercept = attack

    def test_block(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.write("u.txt", "auth0|1")
        self._log_in_until_locked_out(cli, lambda user: user.get("blocked"))

        cli.run("users", "block", "u.txt")

        assert cli.auth0.sessions["auth0|1"] == []

    def test_revoke_with_new_password(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.write("u.txt", "auth0|1")
        self._log_in_until_locked_out(cli, lambda user: "password" in user)

        cli.run("users", "revoke-grants-only", "u.txt", "--rotate-password")

        assert cli.auth0.sessions["auth0|1"] == []

    def test_failed_block_still_revokes(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.auth0.sessions["auth0|1"] = ["s1"]
        cli.write("u.txt", "auth0|1")
        cli.auth0.intercept = lambda method, *_: 500 if method == "PATCH" else None

        result = cli.run("users", "block", "u.txt")

        assert result.exit_code == 1
        assert cli.auth0.sessions["auth0|1"] == []


class TestCheckUnblocked:
    def test_unblocked_users_are_listed(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1"), make_user("auth0|2", blocked=True))
        cli.write("u.txt", "auth0|1", "auth0|2")

        result = cli.run("check-unblocked", "u.txt")

        assert result.exit_code == 0
        assert "auth0|1" in result.stdout
        assert "auth0|2" not in result.stdout

    def test_failed_lookups_are_not_reported_as_blocked(self, cli):
        cli.write("u.txt", "auth0|1", "auth0|2")
        cli.auth0.intercept = lambda *_: 500

        result = cli.run("check-unblocked", "u.txt")

        assert result.exit_code == 1
        assert "All users are blocked" not in result.output
        assert "auth0|1" in result.stdout

    def test_lines_that_are_not_user_ids_are_skipped_and_listed(self, cli):
        cli.auth0 = FakeAuth0(
            make_user("auth0|1", blocked=True), make_user("auth0|2", blocked=True)
        )
        cli.write("u.txt", "auth0|1", "a@example.com", "auth0|2", "auth0|gone")

        result = cli.run("check-unblocked", "u.txt")

        assert result.exit_code == 0, result.output
        assert cli.auth0.called("GET", "/api/v2/users/auth0|2")
        assert "a@example.com" in result.stdout
        assert "auth0|gone" in result.stdout
        assert "All users are blocked" not in result.output

    def test_all_blocked(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", blocked=True))
        cli.write("u.txt", "auth0|1")

        result = cli.run("check-unblocked", "u.txt")

        assert result.exit_code == 0
        assert "All users are blocked." in result.stdout

    def test_resume_keeps_the_users_found_before_the_stop(self, cli):
        users = [f"auth0|{n}" for n in range(60)]
        cli.auth0 = FakeAuth0(*(make_user(u, blocked=True) for u in users[1:]))
        cli.auth0.users["auth0|0"] = make_user("auth0|0")
        cli.write("u.txt", *users)

        def stop_in_second_batch(method, path, params):
            if path.endswith("auth0|55"):
                raise KeyboardInterrupt

        cli.auth0.intercept = stop_in_second_batch
        assert cli.run("check-unblocked", "u.txt").exit_code == 1

        cli.auth0.intercept = lambda *_: None
        result = cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])

        assert result.exit_code == 0, result.output
        assert "auth0|0" in result.stdout.split()


class TestExports:
    def test_failed_lookups_get_a_row_and_the_header_stays(self, cli):
        emails = [f"u{n}@example.com" for n in range(12)]
        cli.auth0 = FakeAuth0(
            *(make_user(f"auth0|{n}", email=e) for n, e in enumerate(emails))
        )
        cli.write("e.txt", *emails)
        # The first batch holds 10 emails, and all of it fails
        cli.auth0.intercept = lambda method, path, params: (
            500 if params.get("email") in emails[:10] else None
        )

        result = cli.run("export-last-login", "e.txt")

        header, rows = _csv_rows(cli)
        assert result.exit_code == 1
        assert header[:2] == ["email", "user_id"]
        assert [row["email"] for row in rows] == emails
        assert {row["status"] for row in rows[:10]} == {"Error (see logs)"}
        assert {row["status"] for row in rows[10:]} == {"Found"}

    @pytest.mark.parametrize("command", ["export-last-login", "fetch-emails"])
    def test_user_id_lookup_error_is_not_reported_as_not_found(self, cli, command):
        cli.write("u.txt", "auth0|1", "auth0|gone")
        cli.auth0.intercept = lambda method, path, _: (
            500 if path.endswith("auth0|1") else None
        )

        result = cli.run(command, "u.txt")

        statuses = [row["status"] for row in _csv_rows(cli)[1]]
        assert result.exit_code == 1
        assert statuses == ["Error (see logs)", "Not Found"]

    @pytest.mark.parametrize("command", ["export-last-login", "fetch-emails"])
    def test_summary_is_shown_without_verbose(self, cli, command):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.write("u.txt", "auth0|1")

        result = cli.run(command, "u.txt")

        assert result.exit_code == 0, result.output
        assert "Not found: 0" in result.stdout

    @pytest.mark.parametrize("command", ["export-last-login", "fetch-emails"])
    def test_interrupted_run_exits_non_zero_and_resumes(self, cli, command):
        cli.auth0 = FakeAuth0(make_user("auth0|1"))
        cli.write("u.txt", "auth0|1")

        def stop(*_):
            raise KeyboardInterrupt

        cli.auth0.intercept = stop
        assert cli.run(command, "u.txt").exit_code == 1

        cli.auth0.intercept = lambda *_: None
        result = cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])
        assert result.exit_code == 0, result.output
        assert [row["status"] for row in _csv_rows(cli)[1]] == ["Found"]

    @pytest.mark.parametrize("command", ["export-last-login", "fetch-emails"])
    def test_refused_token_stops_the_export(self, cli, command):
        cli.write("u.txt", "auth0|1", "auth0|2")
        cli.auth0.intercept = lambda *_: 401

        result = cli.run(command, "u.txt")

        assert result.exit_code == 1
        assert _saved(cli)["remaining_items"] == ["auth0|1", "auth0|2"]


class TestSocialUnlink:
    @staticmethod
    def _linked(user_id, *social_ids, provider="facebook"):
        """A user with a main identity and linked social identities."""
        user = make_user(user_id)
        for social_id in social_ids:
            user["identities"] += make_user(f"{provider}|{social_id}")["identities"]
        return user

    def test_resume_handles_users_found_before_the_stop(self, cli):
        ids = [str(1000 + n) for n in range(60)]
        cli.auth0 = FakeAuth0(*(make_user(f"facebook|{i}") for i in ids))
        cli.write("s.txt", *ids)
        searches = []

        def stop_at_search_55(method, path, params):
            if path == "/api/v2/users":
                searches.append(params)
                if len(searches) == 55:
                    raise KeyboardInterrupt

        cli.auth0.intercept = stop_at_search_55
        assert cli.run("unlink-social-ids", "s.txt").exit_code == 1
        assert len(cli.auth0.users) == 60

        result = cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])

        assert result.exit_code == 0, result.output
        assert cli.auth0.users == {}
        assert _saved(cli)["status"] == "completed"

    def test_stop_during_the_deletes_can_be_resumed(self, cli):
        cli.auth0 = FakeAuth0(*(make_user(f"facebook|{n}") for n in range(5)))
        cli.write("s.txt", *(str(n) for n in range(5)))

        def stop_at_third_delete(method, path, params):
            if (method, path) == ("DELETE", "/api/v2/users/facebook|2"):
                raise KeyboardInterrupt

        cli.auth0.intercept = stop_at_third_delete
        assert cli.run("unlink-social-ids", "s.txt").exit_code == 1
        assert len(cli.auth0.users) == 3

        cli.auth0.intercept = lambda *_: None
        result = cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])

        assert result.exit_code == 0, result.output
        assert cli.auth0.users == {}

    def test_resume_looks_at_users_again_before_deleting(self, cli):
        """Data in the checkpoint can be days old."""
        cli.auth0 = FakeAuth0(make_user("facebook|1"), make_user("facebook|2"))
        cli.write("s.txt", "1", "2")

        def stop(method, *_):
            if method == "DELETE":
                raise KeyboardInterrupt

        cli.auth0.intercept = stop
        cli.run("unlink-social-ids", "s.txt")
        # Before the resume, user 1 links a second identity
        user = cli.auth0.users["facebook|1"]
        user["identities"] += make_user("google-oauth2|9")["identities"]
        cli.auth0.intercept = lambda *_: None

        cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])

        assert not cli.auth0.called("DELETE", "/api/v2/users/facebook|1/")[1:]
        assert "facebook|2" not in cli.auth0.users

    def test_stop_after_an_unlink_still_cleans_up_the_detached_account(self, cli):
        cli.auth0 = FakeAuth0(self._linked("google-oauth2|main", "77"))
        cli.write("s.txt", "77")

        def stop_after_unlink(method, path, params):
            if method == "GET" and "facebook|77" in cli.auth0.users:
                raise KeyboardInterrupt

        cli.auth0.intercept = stop_after_unlink
        assert cli.run("unlink-social-ids", "s.txt").exit_code == 1
        assert "facebook|77" in cli.auth0.users

        cli.auth0.intercept = lambda *_: None
        result = cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])

        assert result.exit_code == 0, result.output
        assert set(cli.auth0.users) == {"google-oauth2|main"}

    def test_database_user_with_the_same_id_is_never_deleted(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|12345"), make_user("facebook|12345"))
        cli.write("s.txt", "12345")

        result = cli.run("unlink-social-ids", "s.txt")

        assert set(cli.auth0.users) == {"auth0|12345"}
        assert "auth0|12345" in result.stdout

    def test_linked_database_identity_is_never_unlinked(self, cli):
        cli.auth0 = FakeAuth0(
            self._linked("google-oauth2|m", "12345", provider="auth0")
        )
        cli.write("s.txt", "12345")

        cli.run("unlink-social-ids", "s.txt")

        assert len(cli.auth0.users["google-oauth2|m"]["identities"]) == 2

    def test_provider_option_leaves_other_providers_alone(self, cli):
        cli.auth0 = FakeAuth0(make_user("github|12345"), make_user("facebook|12345"))
        cli.write("s.txt", "12345")

        result = cli.run("unlink-social-ids", "s.txt", "--provider", "facebook")

        assert result.exit_code == 0, result.output
        assert set(cli.auth0.users) == {"github|12345"}

    def test_provider_option_matches_the_same_identity(self, cli):
        """User has facebook|other and github|12345. Neither is facebook|12345."""
        user = self._linked("github|12345", "other")
        cli.auth0 = FakeAuth0(user)
        cli.write("s.txt", "12345")

        cli.run("unlink-social-ids", "s.txt", "--provider", "facebook")

        assert len(cli.auth0.users["github|12345"]["identities"]) == 2

    def test_provider_is_kept_on_resume(self, cli):
        cli.auth0 = FakeAuth0(make_user("github|1"), make_user("facebook|1"))
        cli.write("s.txt", "1")

        def stop(*_):
            raise KeyboardInterrupt

        cli.auth0.intercept = stop
        cli.run("unlink-social-ids", "s.txt", "--provider", "facebook")
        cli.auth0.intercept = lambda *_: None

        cli.run("checkpoint", "resume", _saved(cli)["checkpoint_id"])

        assert set(cli.auth0.users) == {"github|1"}

    def test_dry_run_uses_the_provider(self, cli):
        cli.auth0 = FakeAuth0(make_user("github|12345"))
        cli.write("s.txt", "12345")

        result = cli.run(
            "unlink-social-ids", "s.txt", "--provider", "facebook", "--dry-run"
        )

        assert "No users would be changed" in result.output

    def test_matches_at_several_providers_give_a_warning(self, cli):
        cli.auth0 = FakeAuth0(make_user("github|1"), make_user("facebook|1"))
        cli.write("s.txt", "1")

        result = cli.run("unlink-social-ids", "s.txt")

        assert "facebook, github" in result.stdout
        assert "--provider" in result.stdout

    @pytest.mark.parametrize("body", [None, {"user_id": "x"}, []])
    def test_unreadable_user_after_unlink_is_not_deleted(self, cli, body):
        main = "google-oauth2|main"
        cli.auth0 = FakeAuth0(self._linked(main, "77"))
        cli.write("s.txt", "77")
        cli.auth0.intercept = lambda method, path, _: (
            FakeResponse(200, body)
            if (method, path) == ("GET", f"/api/v2/users/{main}")
            else None
        )

        result = cli.run("unlink-social-ids", "s.txt")

        assert main in cli.auth0.users
        assert result.exit_code == 1, "the user's state is unknown"

    def test_failed_search_is_not_reported_as_not_found(self, cli):
        cli.write("s.txt", "1")
        cli.auth0.intercept = lambda *_: 500

        result = cli.run("unlink-social-ids", "s.txt")

        assert result.exit_code == 1
        results = _saved(cli)["results"]
        assert (results["failed_users"], results["not_found_users"]) == (["1"], [])

    def test_failed_delete_gives_a_non_zero_exit_code(self, cli):
        cli.auth0 = FakeAuth0(make_user("facebook|1"))
        cli.write("s.txt", "1")
        cli.auth0.intercept = lambda method, *_: 500 if method == "DELETE" else None

        assert cli.run("unlink-social-ids", "s.txt").exit_code == 1

    def test_declined_production_run_can_be_resumed(self, cli):
        cli.auth0 = FakeAuth0(make_user("facebook|1"))
        cli.write("s.txt", "1")

        cli.run("unlink-social-ids", "s.txt", "prod", answer="no\n")
        assert "facebook|1" in cli.auth0.users
        saved = _saved(cli)
        assert saved["status"] == "cancelled"

        cli.run("checkpoint", "resume", saved["checkpoint_id"], answer="unlink\n")
        assert cli.auth0.users == {}
