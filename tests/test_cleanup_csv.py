import csv
import os
import tempfile
from unittest.mock import patch

import pytest

from src.deletepy.utils.csv_utils import (
    _handle_conversion,
    clean_identifier,
    extract_identifiers_from_csv,
    find_best_column,
    write_identifiers_to_file,
)
from tests.fake_auth0 import FakeAuth0, FakeResponse, make_user


class TestFindBestColumn:
    def test_finds_detail_data_pattern(self):
        headers = ["timestamp", "detail.data.userId", "region"]
        result = find_best_column(headers)
        assert result == "detail.data.userId"

    def test_finds_username_pattern(self):
        headers = ["id", "userName", "status"]
        result = find_best_column(headers)
        assert result == "userName"

    def test_finds_userid_pattern(self):
        headers = ["created", "userId", "active"]
        result = find_best_column(headers)
        assert result == "userId"

    def test_finds_email_pattern(self):
        headers = ["name", "email", "phone"]
        result = find_best_column(headers)
        assert result == "email"

    def test_case_insensitive_matching(self):
        headers = ["ID", "USERNAME", "EMAIL"]
        result = find_best_column(headers)
        assert result == "USERNAME"

    def test_returns_none_for_no_match(self):
        headers = ["column1", "column2", "column3"]
        result = find_best_column(headers)
        assert result is None


class TestCleanIdentifier:
    def test_cleans_at_pattern(self):
        result = clean_identifier("user_at_example.com")
        assert result == "user@example.com"

    def test_cleans_double_underscore_pattern(self):
        result = clean_identifier("user__example.com")
        assert result == "user@example.com"

    def test_strips_whitespace(self):
        result = clean_identifier("  user@example.com  ")
        assert result == "user@example.com"

    def test_handles_empty_string(self):
        result = clean_identifier("")
        assert result == ""

    def test_handles_none(self):
        result = clean_identifier(None)
        assert result == ""

    def test_handles_whitespace_only(self):
        result = clean_identifier("   ")
        assert result == ""

    def test_preserves_auth0_ids(self):
        result = clean_identifier("auth0|123456789")
        assert result == "auth0|123456789"

    @pytest.mark.parametrize(
        "user_id", ["oauth2|my__conn|42", "waad|jane_at_example.com", "ad|corp|a__b"]
    )
    def test_preserves_ids_of_any_provider(self, user_id):
        assert clean_identifier(user_id) == user_id

    def test_preserves_normal_emails(self):
        result = clean_identifier("user@example.com")
        assert result == "user@example.com"


class TestExtractIdentifiersFromCSV:
    def test_detects_plain_text_auth0_ids(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            temp.write("auth0|123456789\nauth0|987654321\n")
            temp_path = temp.name

        try:
            result = extract_identifiers_from_csv(temp_path)
            assert len(result) == 2
            assert result == ["auth0|123456789", "auth0|987654321"]
        finally:
            os.unlink(temp_path)

    def test_detects_plain_text_emails_with_at(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            temp.write("user@example.com\ntest@domain.org\n")
            temp_path = temp.name

        try:
            result = extract_identifiers_from_csv(temp_path, interactive=False)
            assert len(result) == 2
            assert result == ["user@example.com", "test@domain.org"]
        finally:
            os.unlink(temp_path)

    def test_detects_plain_text_emails_with_underscore_patterns(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            temp.write("user_at_example.com\ntest__domain.org\n")
            temp_path = temp.name

        try:
            result = extract_identifiers_from_csv(temp_path, interactive=False)
            assert len(result) == 2
            assert result == ["user@example.com", "test@domain.org"]
        finally:
            os.unlink(temp_path)

    def test_processes_csv_with_detail_data_column(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            writer = csv.writer(temp)
            writer.writerow(["timestamp", "detail.data.userId", "status"])
            writer.writerow(["2023-01-01", "auth0|123456789", "success"])
            writer.writerow(["2023-01-02", "auth0|987654321", "failed"])
            temp_path = temp.name

        try:
            result = extract_identifiers_from_csv(temp_path)
            assert len(result) == 2
            assert result == ["auth0|123456789", "auth0|987654321"]
        finally:
            os.unlink(temp_path)

    def test_processes_csv_with_username_column(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            writer = csv.writer(temp)
            writer.writerow(["id", "userName", "active"])
            writer.writerow(["1", "user_at_example.com", "true"])
            writer.writerow(["2", "test__domain.org", "false"])
            temp_path = temp.name

        try:
            # Use non-interactive mode to avoid prompts during testing
            result = extract_identifiers_from_csv(
                temp_path, env=None, output_type="user_id", interactive=False
            )
            assert len(result) == 2
            assert result == ["user@example.com", "test@domain.org"]
        finally:
            os.unlink(temp_path)

    def test_fallback_to_first_column(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            writer = csv.writer(temp)
            writer.writerow(["random_col", "other_col"])
            writer.writerow(["auth0|123456789", "data"])
            writer.writerow(["auth0|987654321", "more_data"])
            temp_path = temp.name

        try:
            result = extract_identifiers_from_csv(temp_path)
            assert len(result) == 2
            assert result == ["auth0|123456789", "auth0|987654321"]
        finally:
            os.unlink(temp_path)

    def test_skips_empty_identifiers(self):
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            temp.write("auth0|123456789\n\n   \nauth0|987654321\n")
            temp_path = temp.name

        try:
            result = extract_identifiers_from_csv(temp_path)
            assert len(result) == 2
            assert result == ["auth0|123456789", "auth0|987654321"]
        finally:
            os.unlink(temp_path)


class TestPlainListKeepsItsFirstLine:
    """The first line of a list is a user unless it is a known column name."""

    @pytest.mark.parametrize(
        "first",
        ["oauth2|conn|1", "waad|abc", "10157490928027692", "jane.doe", "user123"],
    )
    def test_first_user_is_kept(self, tmp_path, first):
        path = tmp_path / "ids.txt"
        path.write_text(f"{first}\nauth0|2\nauth0|3\n")

        result = extract_identifiers_from_csv(str(path), interactive=False)

        assert result == [first, "auth0|2", "auth0|3"]

    @pytest.mark.parametrize(
        "header",
        ["user_id", "User ID", '"email"', "userName", "detail.data.user_id", "id"],
    )
    def test_known_header_is_dropped(self, tmp_path, header):
        path = tmp_path / "ids.csv"
        path.write_text(f"{header}\nauth0|2\nauth0|3\n")

        result = extract_identifiers_from_csv(str(path), interactive=False)

        assert result == ["auth0|2", "auth0|3"]


class TestConversionToUserIds:
    def _cleaned(self, cli):
        return (cli.path / "cleaned_ids.csv").read_text().splitlines()

    def test_email_becomes_the_user_id(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", email="jane@example.com"))
        cli.write("ids.csv", "Jane@example.com")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 0, result.output
        assert self._cleaned(cli) == ["auth0|1"]

    def test_unknown_email_is_kept_and_reported(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", email="jane@example.com"))
        cli.write("ids.csv", "jane@example.com", "gone@example.com")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["auth0|1", "gone@example.com"]
        assert "could not be converted" in result.stdout
        assert "gone@example.com" in result.stdout

    def test_email_after_many_user_ids_is_converted_too(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|9", email="jane@example.com"))
        ids = [f"auth0|{i}" for i in range(6)]
        cli.write("ids.csv", *ids, "jane@example.com")

        cli.run("cleanup-csv", "ids.csv", "dev")

        assert self._cleaned(cli) == [*ids, "auth0|9"]

    def test_failed_lookup_is_kept_and_reported(self, cli):
        cli.auth0.intercept = lambda *_: 500
        cli.write("ids.csv", "jane@example.com")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["jane@example.com"]
        assert "could not be converted" in result.stdout

    def test_shared_username_is_not_resolved_to_the_first_user(self, cli):
        cli.auth0 = FakeAuth0(
            make_user("auth0|first", username="jane"),
            make_user("auth0|second", username="jane"),
        )
        cli.write("ids.csv", "username", "jane")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["jane"]
        assert "auth0|first" in result.stdout
        assert "auth0|second" in result.stdout

    def test_unique_username_is_resolved(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", username="jane"))
        cli.write("ids.csv", "username", "jane")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 0, result.output
        assert self._cleaned(cli) == ["auth0|1"]

    def test_username_cannot_change_the_search(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|admin", username="admin"))
        crafted = 'x" OR username:"admin'
        cli.write("ids.csv", "username", crafted)

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert self._cleaned(cli) == [crafted]

    def test_user_with_another_username_is_not_used(self, cli):
        other = make_user("auth0|other", username="janet")
        cli.auth0.intercept = lambda *_: FakeResponse(200, {"users": [other]})
        cli.write("ids.csv", "username", "jane")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["jane"]

    def test_username_with_capitals_is_resolved(self, cli):
        jane = make_user("auth0|1", username="jane")
        cli.auth0.intercept = lambda *_: FakeResponse(200, {"users": [jane]})
        cli.write("ids.csv", "username", "Jane")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 0, result.output
        assert self._cleaned(cli) == ["auth0|1"]

    def test_user_without_an_email_is_reported(self, cli):
        cli.auth0 = FakeAuth0(make_user("auth0|1", email=None))
        cli.write("ids.csv", "auth0|1")

        result = cli.run("cleanup-csv", "ids.csv", "dev", "--output-type", "email")

        assert result.exit_code == 1
        assert "could not be converted" in result.stdout

    def test_one_token_is_enough_for_all_rows(self, cli):
        cli.auth0 = FakeAuth0(
            *(make_user(f"auth0|{i}", username=f"user__{i}") for i in range(5))
        )
        cli.write("ids.csv", *(f"user__{i}" for i in range(5)))

        cli.run("cleanup-csv", "ids.csv", "dev")

        assert self._cleaned(cli) == [f"auth0|{i}" for i in range(5)]
        assert len(cli.tokens) == 1


class TestWriteIdentifiersToFile:
    def test_writes_identifiers_to_file(self):
        identifiers = ["auth0|123456789", "user@example.com", "auth0|987654321"]

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            temp_path = temp.name

        try:
            write_identifiers_to_file(identifiers, temp_path)

            with open(temp_path) as f:
                content = f.read().strip()
                lines = content.split("\n")
                assert len(lines) == 3
                assert lines == identifiers
        finally:
            os.unlink(temp_path)

    def test_writes_empty_list(self):
        identifiers = []

        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".csv") as temp:
            temp_path = temp.name

        try:
            write_identifiers_to_file(identifiers, temp_path)

            with open(temp_path) as f:
                content = f.read()
                assert content == ""
        finally:
            os.unlink(temp_path)


class TestEnvironmentQuestion:
    """Without an env, the user is asked whether to fetch data from Auth0."""

    @pytest.mark.parametrize("answers", [[""], EOFError, KeyboardInterrupt])
    def test_skipping_keeps_the_original_identifiers(self, answers):
        with (
            patch("builtins.input", side_effect=answers),
            patch("src.deletepy.utils.csv_utils._convert_to_output_type") as convert,
        ):
            result = _handle_conversion(["auth0|1"], "email", env=None)

        assert result == (["auth0|1"], [])
        convert.assert_not_called()

    def test_choosing_an_environment_fetches_from_it(self):
        with (
            patch("builtins.input", return_value="PROD"),
            patch(
                "src.deletepy.utils.csv_utils._convert_to_output_type",
                return_value=(["a@example.com"], []),
            ) as convert,
        ):
            result = _handle_conversion(["auth0|1"], "email", env=None)

        assert result == (["a@example.com"], [])
        convert.assert_called_once_with(["auth0|1"], "email", "prod")
