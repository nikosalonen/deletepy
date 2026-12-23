"""Tests for domain-ops helpers."""

from unittest.mock import patch

import pytest

from src.deletepy.operations.domain_ops import check_email_domains
from tests.fake_auth0 import FakeAuth0, make_user


class TestCheckEmailDomainsCaseInsensitivity:
    """Domain-list matching must be case-insensitive."""

    @patch("src.deletepy.operations.domain_ops.shutdown_requested", return_value=False)
    def test_blocked_list_mixed_case(self, _mock_shutdown):
        """A mixed-case entry in blocked_domains must still match a lowercase email domain."""
        result = check_email_domains(
            ["user@gmail.com"],
            blocked_domains=["Gmail.com"],
        )

        assert len(result["blocked"]) == 1
        assert result["blocked"][0]["email"] == "user@gmail.com"
        assert not result["allowed"]

    @patch("src.deletepy.operations.domain_ops.shutdown_requested", return_value=False)
    def test_allowed_list_mixed_case(self, _mock_shutdown):
        """A mixed-case entry in allowed_domains must still match a lowercase email domain."""
        result = check_email_domains(
            ["user@example.com"],
            allowed_domains=["Example.COM"],
        )

        assert len(result["allowed"]) == 1
        assert result["allowed"][0]["email"] == "user@example.com"
        assert not result["blocked"]

    @patch("src.deletepy.operations.domain_ops.shutdown_requested", return_value=False)
    def test_no_domain_lists_all_allowed(self, _mock_shutdown):
        """When no domain lists are provided, valid emails fall into `allowed`."""
        result = check_email_domains(["a@x.com", "b@y.com"])

        assert len(result["allowed"]) == 2
        assert not result["blocked"]


class TestCheckEmailDomainsTotalChecked:
    """`total_checked` must reflect every email that entered the loop."""

    @patch("src.deletepy.operations.domain_ops.shutdown_requested", return_value=False)
    def test_counts_validation_errors(self, _mock_shutdown):
        """Validation failures must still bump total_checked."""
        emails = ["invalid@", "foo@bar.com"]
        result = check_email_domains(emails)

        assert result["total_checked"] == len(emails)
        assert len(result["errors"]) >= 1


class TestCheckDomainsCommand:
    def test_blocked_and_allowed_users_are_told_apart(self, cli):
        cli.auth0 = FakeAuth0(
            make_user("auth0|1", email="a@good.com"),
            make_user("auth0|2", email="b@bad.com"),
        )
        cli.write("u.txt", "auth0|1", "auth0|2")

        result = cli.run("check-domains", "u.txt", "--blocked", "bad.com")

        assert result.exit_code == 0, result.output
        assert "Allowed emails: 1" in result.stdout
        assert "b@bad.com" in result.stdout

    def test_every_domain_outside_the_allowed_list_is_blocked(self, cli):
        cli.write("u.txt", "a@one.com", "b@two.com", "c@three.com")

        result = cli.run(
            "check-domains", "u.txt", "--allowed", "one.com", "--allowed", "two.com"
        )

        assert result.exit_code == 0, result.output
        assert "Blocked emails: 1" in result.stdout
        assert "c@three.com" in result.stdout

    def test_email_lines_need_no_lookup(self, cli):
        cli.write("u.txt", "a@bad.com")

        result = cli.run("check-domains", "u.txt", "--blocked", "bad.com")

        assert "a@bad.com" in result.stdout
        assert cli.auth0.calls == []

    def test_all_blocked_emails_are_listed(self, cli):
        cli.write("u.txt", *(f"user{i}@bad.com" for i in range(15)))

        result = cli.run("check-domains", "u.txt", "--blocked", "bad.com")

        assert "user14@bad.com" in result.stdout

    def test_a_domain_list_is_required(self, cli):
        cli.write("u.txt", "a@bad.com")

        result = cli.run("check-domains", "u.txt")

        assert result.exit_code == 2
        assert "--allowed" in result.output

    @pytest.mark.parametrize("domain", ["not a domain", "jane@bad.com", "bad"])
    def test_malformed_domain_is_refused(self, cli, domain):
        cli.write("u.txt", "a@bad.com")

        result = cli.run("check-domains", "u.txt", "--blocked", domain)

        assert result.exit_code == 2

    def test_users_that_could_not_be_looked_up_are_reported(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", email="a@good.com"))
        cli.auth0.intercept = lambda method, path, _: (
            500 if path.endswith("auth0|2") else None
        )
        cli.write("u.txt", "auth0|1", "auth0|2", "auth0|3", "not-an-id")

        result = cli.run("check-domains", "u.txt", "--blocked", "bad.com")

        assert result.exit_code == 1
        assert "Allowed emails: 1" in result.stdout
        for line in ("auth0|2", "auth0|3", "not-an-id"):
            assert line in result.stdout
