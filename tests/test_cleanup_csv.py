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

    @pytest.mark.parametrize("encoded", ["jane_at_example.com", "jane__example.com"])
    @pytest.mark.parametrize("problem", ["failed", "several users", "no user"])
    @pytest.mark.parametrize("env", [["dev"], []], ids=["argument", "prompt"])
    def test_encoded_username_never_becomes_another_person(
        self, cli, encoded, problem, env
    ):
        """jane@example.com is an address of somebody else."""
        janes = {"failed": 1, "several users": 2, "no user": 0}[problem]
        cli.auth0 = FakeAuth0(
            make_user("auth0|other", email="jane@example.com"),
            *(make_user(f"auth0|j{n}", username=encoded) for n in range(janes)),
        )
        if problem == "failed":
            cli.auth0.intercept = lambda method, path, _: (
                500 if path == "/api/v2/users" else None
            )
        cli.write("ids.csv", encoded)

        result = cli.run("cleanup-csv", "ids.csv", *env, answer="dev\n")

        assert result.exit_code == 1
        assert self._cleaned(cli) == [encoded]
        assert "could not be converted" in result.stdout

    def test_encoded_value_in_an_email_column_is_looked_up(self, cli):
        cli.auth0 = FakeAuth0(
            make_user("auth0|1", username="jane_at_example.com", email="jane@work.fi")
        )
        cli.write("ids.csv", "id,email", "1,jane_at_example.com", "2,bob@example.com")

        cli.run("cleanup-csv", "ids.csv", "dev", "--output-type", "email")

        assert self._cleaned(cli) == ["jane@work.fi", "bob@example.com"]

    def test_refused_token_keeps_the_values_already_converted(self, cli):
        emails = [f"{name}@example.com" for name in "abc"]
        cli.auth0 = FakeAuth0(
            *(make_user(f"auth0|{email[0]}", email=email) for email in emails)
        )
        cli.auth0.intercept = lambda method, path, params: (
            None if params.get("email") == emails[0] else 401
        )
        cli.write("ids.csv", *emails, "auth0|d")

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["auth0|a", *emails[1:], "auth0|d"]
        assert "2 value(s) could not be converted" in result.stdout
        assert len(cli.auth0.calls) == 3, "one user, then one refusal and its retry"

    def test_decoding_without_an_environment_is_called_a_guess(self, cli):
        cli.write("ids.csv", "jane_at_example.com")

        result = cli.run("cleanup-csv", "ids.csv", answer="\n")

        assert self._cleaned(cli) == ["jane@example.com"]
        assert "guess" in result.stdout

    @pytest.mark.parametrize("header", ["user_id", "userId", "detail.data.user_id"])
    def test_empty_cell_uses_the_user_id_of_the_row(self, cli, header):
        cli.auth0 = FakeAuth0(make_user("auth0|1", email="a@example.com"))
        cli.write("ids.csv", f"{header},email", "auth0|1,", "auth0|2,b@example.com")

        result = cli.run("cleanup-csv", "ids.csv", "dev", "--output-type", "email")

        assert result.exit_code == 0, result.output
        assert self._cleaned(cli) == ["a@example.com", "b@example.com"]

    @pytest.mark.parametrize("env", [["dev"], []])
    def test_row_without_any_identifier_is_reported(self, cli, env):
        cli.write("ids.csv", "user_id,note", "auth0|1,x", ",y", ",", "auth0|2,z")

        result = cli.run("cleanup-csv", "ids.csv", *env)

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["auth0|1", "auth0|2"]
        assert "line 3" in result.stdout
        assert "line 4" not in result.stdout, "an empty row is not a user"

    def test_empty_username_is_reported(self, cli):
        cli.write("ids.csv", "user_id,user_name", "auth0|1,jane", "auth0|2,")

        result = cli.run("cleanup-csv", "ids.csv", "--output-type", "username")

        assert result.exit_code == 1
        assert self._cleaned(cli) == ["jane"]
        assert "line 3" in result.stdout


class TestListWithSeveralColumns:
    """A file without a header must not lose its first user."""

    @pytest.mark.parametrize(
        ("lines", "expected"),
        [
            (["david@example.com,David", "b@example.com,Bo"], "email"),
            (["auth0|1,david@example.com", "auth0|2,b@example.com"], "user_id"),
            (["David,david@example.com", "Bo,b@example.com"], "email"),
            (['"auth0|1","Id, David"', '"auth0|2","Bo"'], "user_id"),
            (["10157490928027692,David", "10157490928027693,Bo"], "number"),
        ],
    )
    def test_every_line_gives_its_identifier(self, tmp_path, lines, expected):
        path = tmp_path / "ids.csv"
        path.write_text("\n".join(lines) + "\n")

        result = extract_identifiers_from_csv(str(path), interactive=False)

        assert (
            result
            == {
                "email": ["david@example.com", "b@example.com"],
                "user_id": ["auth0|1", "auth0|2"],
                "number": ["10157490928027692", "10157490928027693"],
            }[expected]
        )

    @pytest.mark.parametrize(
        ("lines", "expected"),
        [
            (["auth0|1,auth0|boss", "broken,auth0|boss"], ["auth0|1", "broken"]),
            (["broken,auth0|boss", "auth0|1,auth0|boss"], ["broken", "auth0|1"]),
            (["auth0|1,boss@example.com", ",boss@example.com"], ["auth0|1"]),
        ],
    )
    def test_user_is_never_taken_from_another_column(self, cli, lines, expected):
        """The second column can be somebody else, such as the user's manager."""
        cli.auth0 = FakeAuth0(make_user("auth0|boss"))
        cli.write("ids.csv", *lines)

        result = cli.run("cleanup-csv", "ids.csv", "dev")

        assert result.exit_code == 1
        assert (cli.path / "cleaned_ids.csv").read_text().splitlines() == expected
        assert ("broken: no such user" if "broken" in expected else "line 2") in (
            result.stdout
        )

    def test_email_output_takes_the_email_of_a_line(self, tmp_path):
        path = tmp_path / "ids.csv"
        path.write_text("auth0|1,a@example.com\nauth0|2,b@example.com\n")

        result = extract_identifiers_from_csv(
            str(path), output_type="email", interactive=False
        )

        assert result == ["a@example.com", "b@example.com"]

    @pytest.mark.parametrize(
        "header", ["ip,userId,userName", "timestamp,detail.data.user_id", "Email,Name"]
    )
    def test_header_is_still_recognized(self, tmp_path, header):
        path = tmp_path / "ids.csv"
        cells = [
            "auth0|1" if "id" in h.lower() else "x@y.fi" for h in header.split(",")
        ]
        path.write_text(f"{header}\n{','.join(cells)}\n")

        result = extract_identifiers_from_csv(str(path), interactive=False)

        assert result == (["auth0|1"] if "auth0|1" in cells else ["x@y.fi"])


def test_failed_lookup_returns_the_encoded_username(cli):
    from deletepy import resolve_encoded_username

    cli.auth0.intercept = lambda *_: 500

    assert resolve_encoded_username("jane_at_example.com", "dev") == (
        "jane_at_example.com"
    )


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
