import os
import tempfile
from unittest.mock import patch

import pytest

from src.deletepy.utils.file_utils import read_user_ids, read_user_ids_generator


def test_read_user_ids():
    # Create a temporary file with test data
    with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
        temp.write("user1\nuser2\nuser3\n")
        temp_path = temp.name

    try:
        # Test reading user IDs
        result = read_user_ids(temp_path)
        assert len(result) == 3
        assert result == ["user1", "user2", "user3"]

        # Test reading empty file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as empty_temp:
            empty_path = empty_temp.name

        empty_result = read_user_ids(empty_path)
        assert len(empty_result) == 0

    finally:
        # Cleanup
        os.unlink(temp_path)
        os.unlink(empty_path)


def test_read_user_ids_generator():
    # Create a temporary file with test data
    with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
        temp.write("user1\nuser2\nuser3\n")
        temp_path = temp.name

    try:
        # Test reading user IDs using generator
        result = list(read_user_ids_generator(temp_path))
        assert len(result) == 3
        assert result == ["user1", "user2", "user3"]

        # Test reading empty file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as empty_temp:
            empty_path = empty_temp.name

        empty_result = list(read_user_ids_generator(empty_path))
        assert len(empty_result) == 0

    finally:
        # Cleanup
        os.unlink(temp_path)
        os.unlink(empty_path)


def test_read_user_ids_file_not_found():
    # The function handles file not found gracefully and returns empty list
    result = read_user_ids("nonexistent_file.txt")
    assert result == []


def test_read_user_ids_generator_file_not_found():
    # The generator function handles file not found gracefully and returns empty generator
    result = list(read_user_ids_generator("nonexistent_file.txt"))
    assert result == []


@pytest.fixture
def mock_requests(request):
    """Create a mock requests module.

    This fixture automatically determines which module to patch based on the test module name.
    """
    module_name = request.module.__name__.replace("test_", "")
    with patch(f"{module_name}.requests") as mock:
        yield mock


# =============================================================================
# Tests for get_stderr_console singleton
# =============================================================================


class TestGetStderrConsole:
    """Tests for the shared stderr console singleton."""

    def teardown_method(self):
        """Reset the singleton between tests."""
        import src.deletepy.utils.rich_utils as mod

        mod._stderr_console = None

    def test_returns_console(self):
        from src.deletepy.utils.rich_utils import get_stderr_console

        console = get_stderr_console()
        from rich.console import Console

        assert isinstance(console, Console)

    def test_singleton(self):
        from src.deletepy.utils.rich_utils import get_stderr_console

        c1 = get_stderr_console()
        c2 = get_stderr_console()
        assert c1 is c2

    def test_writes_to_stderr(self):
        from src.deletepy.utils.rich_utils import get_stderr_console

        console = get_stderr_console()
        assert console.stderr is True


# =============================================================================
# Tests for live_progress context manager
# =============================================================================


class TestLiveProgress:
    """Tests for the live_progress context manager."""

    def test_zero_total_yields_noop(self):
        from src.deletepy.utils.display_utils import live_progress

        with live_progress(0, "Testing") as advance:
            advance()  # Should not raise
            advance(5)  # Should not raise

    @patch("src.deletepy.utils.display_utils._RICH_PROGRESS_AVAILABLE", False)
    @patch("src.deletepy.utils.display_utils.show_progress")
    @patch("src.deletepy.utils.display_utils.clear_progress_line")
    def test_fallback_to_ascii(self, mock_clear, mock_show):
        from src.deletepy.utils.display_utils import live_progress

        with live_progress(3, "Fallback") as advance:
            advance()
            advance()
            advance()

        assert mock_show.call_count == 3
        mock_clear.assert_called_once()

    def test_rich_progress_path(self):
        """Test that Rich progress path works when Rich is available."""
        from src.deletepy.utils.display_utils import live_progress

        counter = 0
        with live_progress(3, "Rich test") as advance:
            for _ in range(3):
                advance()
                counter += 1

        assert counter == 3

    def test_advance_with_step(self):
        """Test that advance accepts a step parameter."""
        from src.deletepy.utils.display_utils import live_progress

        with live_progress(10, "Step test") as advance:
            advance(5)
            advance(5)


class TestGracefulShutdown:
    """graceful_shutdown() turns the first Ctrl-C into a flag, the second into a stop."""

    def test_first_signal_sets_flag_second_raises(self):
        import signal

        from src.deletepy.utils.display_utils import (
            graceful_shutdown,
            shutdown_requested,
        )

        with graceful_shutdown():
            handler = signal.getsignal(signal.SIGINT)
            assert shutdown_requested() is False

            handler(signal.SIGINT, None)
            assert shutdown_requested() is True

            with pytest.raises(KeyboardInterrupt):
                handler(signal.SIGINT, None)

    def test_handlers_and_flag_are_restored_on_exit(self):
        import signal

        from src.deletepy.utils.display_utils import (
            graceful_shutdown,
            shutdown_requested,
        )

        # Handlers this test owns, so a leak from an earlier test cannot make
        # "before" and "after" the same leaked handler.
        def sentinel_int(signum, frame):
            pass

        def sentinel_term(signum, frame):
            pass

        signal.signal(signal.SIGINT, sentinel_int)
        signal.signal(signal.SIGTERM, sentinel_term)

        with graceful_shutdown():
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            assert shutdown_requested() is True

        assert signal.getsignal(signal.SIGINT) is sentinel_int
        assert signal.getsignal(signal.SIGTERM) is sentinel_term
        assert shutdown_requested() is False

    def test_deferred_shutdown_lets_the_block_finish(self, capfd):
        import signal

        from src.deletepy.utils.display_utils import (
            deferred_shutdown,
            shutdown_requested,
        )

        def sentinel(signum, frame):
            pass

        signal.signal(signal.SIGINT, sentinel)
        signal.signal(signal.SIGTERM, sentinel)

        with deferred_shutdown():
            handler = signal.getsignal(signal.SIGINT)
            handler(signal.SIGINT, None)
            handler(signal.SIGINT, None)  # A second signal does not raise.
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            assert shutdown_requested() is False

        assert signal.getsignal(signal.SIGINT) is sentinel
        assert signal.getsignal(signal.SIGTERM) is sentinel
        assert "Finishing the summary" in capfd.readouterr().err

    def test_handler_does_not_write_through_buffered_output(self, capfd):
        """The handler must not print or log.

        The signal can land while the main thread is writing a line, and a
        second buffered write from the handler raises "reentrant call".
        """
        import signal

        from src.deletepy.utils.display_utils import graceful_shutdown

        reentrant = RuntimeError("reentrant call inside <_io.BufferedWriter>")
        with (
            patch(
                "src.deletepy.utils.display_utils.print_warning",
                side_effect=reentrant,
            ),
            patch("src.deletepy.utils.output.print_warning", side_effect=reentrant),
            graceful_shutdown(),
        ):
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)

        assert "Shutdown requested" in capfd.readouterr().err


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("user@example.com", True),
        ("samlp|my-connection|john@example.com", False),
        ("auth0|123", False),
        ("no-at-sign", False),
    ],
)
def test_looks_like_email(value, expected):
    """A value with a pipe is a user ID, even when it contains an @ sign."""
    from src.deletepy.utils.auth_utils import looks_like_email

    assert looks_like_email(value) is expected


class TestConfirmAction:
    """confirm_action: one y/N question that never crashes on odd input."""

    @staticmethod
    def _ask(answers, default=False):
        from src.deletepy.utils.display_utils import confirm_action

        with patch("builtins.input", side_effect=answers) as mock_input:
            result = confirm_action("Delete checkpoint cp-1?", default=default)
        return result, mock_input

    @pytest.mark.parametrize("answer", ["y", "Y", "yes", " YES "])
    def test_yes_answers_confirm(self, answer):
        result, _ = self._ask([answer])
        assert result is True

    @pytest.mark.parametrize("answer", ["n", "No", ""])
    def test_no_or_empty_cancels_by_default(self, answer, capsys):
        result, _ = self._ask([answer])
        assert result is False
        assert "Cancelled." in capsys.readouterr().out

    def test_empty_answer_uses_a_yes_default(self):
        result, _ = self._ask([""], default=True)
        assert result is True

    def test_prompt_shows_the_default(self):
        _, mock_input = self._ask(["n"])
        assert mock_input.call_args.args[0] == "Delete checkpoint cp-1? [y/N]: "

    def test_unclear_answer_asks_again(self, capsys):
        result, mock_input = self._ask(["maybe", "y"])
        assert result is True
        assert mock_input.call_count == 2
        assert "Please answer y or n." in capsys.readouterr().out

    def test_gives_up_after_three_unclear_answers(self):
        result, mock_input = self._ask(["a", "b", "c", "y"])
        assert result is False
        assert mock_input.call_count == 3

    @pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
    def test_closed_input_or_ctrl_c_cancels(self, error, capsys):
        result, _ = self._ask(error)
        assert result is False
        assert "Cancelled." in capsys.readouterr().out


class TestConfirmByTyping:
    """confirm_by_typing: the user must type the exact word."""

    @staticmethod
    def _type(answers):
        from src.deletepy.utils.display_utils import confirm_by_typing

        with patch("builtins.input", side_effect=answers) as mock_input:
            result = confirm_by_typing("delete")
        return result, mock_input

    @pytest.mark.parametrize("answer", ["delete", "DELETE", " delete "])
    def test_the_word_confirms(self, answer):
        result, _ = self._type([answer])
        assert result is True

    def test_prompt_names_the_word(self):
        _, mock_input = self._type([""])
        assert "Type 'delete' to continue" in mock_input.call_args.args[0]

    def test_wrong_word_cancels_and_says_why(self, capsys):
        result, mock_input = self._type(["y"])
        out = capsys.readouterr().out
        assert result is False
        # No second chance: a wrong word on a destructive prompt is a stop.
        assert mock_input.call_count == 1
        assert "You typed 'y', not 'delete'." in out
        assert "Cancelled." in out

    @pytest.mark.parametrize("answers", [[""], EOFError, KeyboardInterrupt])
    def test_empty_or_closed_input_cancels(self, answers, capsys):
        result, _ = self._type(answers)
        assert result is False
        assert "Cancelled." in capsys.readouterr().out


class TestConfirmInProduction:
    """confirm_in_production: one summary layout for every production prompt."""

    def test_change_shows_summary_and_requires_the_word(self, capsys):
        from src.deletepy.utils.display_utils import confirm_in_production

        with patch("builtins.input", return_value="unlink") as mock_input:
            result = confirm_in_production(
                "Unlink social identities",
                ["Delete 2 users", "Unlink 3 identities"],
                tenant="acme.eu.auth0.com",
                confirm_word="unlink",
                warnings=["Something to know"],
            )
        out = capsys.readouterr().out
        assert result is True
        assert "PRODUCTION" in out
        assert "acme.eu.auth0.com" in out
        assert "Unlink social identities" in out
        assert "- Delete 2 users" in out
        assert "- Unlink 3 identities" in out
        assert "Something to know" in out
        assert "Type 'unlink'" in mock_input.call_args.args[0]

    def test_read_only_work_asks_yes_or_no(self):
        from src.deletepy.utils.display_utils import confirm_in_production

        with patch("builtins.input", return_value="y") as mock_input:
            result = confirm_in_production(
                "Export 3 users", ["Nothing is changed."], tenant="acme.auth0.com"
            )
        assert result is True
        assert mock_input.call_args.args[0] == "Continue? [y/N]: "

    def test_unknown_tenant_is_shown_as_unknown(self, capsys):
        from src.deletepy.utils.display_utils import confirm_in_production

        with patch("builtins.input", return_value="n"):
            confirm_in_production("Export 3 users", tenant=None)
        assert "tenant: unknown" in capsys.readouterr().out


class TestConfirmProductionOperation:
    """The users block/delete/revoke-grants-only production prompt."""

    @staticmethod
    def _confirm(operation, count, answer, **kwargs):
        from src.deletepy.utils.display_utils import confirm_production_operation

        with patch("builtins.input", return_value=answer) as mock_input:
            result = confirm_production_operation(operation, count, **kwargs)
        return result, mock_input.call_args.args[0]

    @pytest.mark.parametrize(
        ("operation", "word", "summary"),
        [
            ("block", "block", "Block 3 users"),
            ("delete", "delete", "Delete 3 users"),
            ("revoke-grants-only", "revoke", "Revoke sessions and grants for 3 users"),
        ],
    )
    def test_each_operation_has_its_own_word(self, operation, word, summary, capsys):
        result, prompt = self._confirm(operation, 3, word, tenant="acme.auth0.com")
        out = capsys.readouterr().out
        assert result is True
        assert summary in out
        assert "acme.auth0.com" in out
        assert f"Type '{word}'" in prompt

    def test_typing_yes_no_longer_confirms(self):
        result, _ = self._confirm("delete", 3, "yes")
        assert result is False

    def test_delete_says_it_cannot_be_undone(self, capsys):
        self._confirm("delete", 3, "")
        assert "cannot be undone" in capsys.readouterr().out

    def test_block_says_users_can_be_unblocked(self, capsys):
        self._confirm("block", 3, "")
        assert "unblock" in capsys.readouterr().out

    def test_one_user_is_singular(self, capsys):
        self._confirm("delete", 1, "")
        out = capsys.readouterr().out
        assert "Delete 1 user\n" in out

    def test_modifiers_are_listed_as_warnings(self, capsys):
        self._confirm("block", 2, "", rotate_password=True, force_otp=True)
        out = capsys.readouterr().out
        assert "--rotate-password" in out
        assert "--force-otp" in out

    def test_rejects_a_non_positive_count(self):
        from src.deletepy.utils.display_utils import confirm_production_operation

        with pytest.raises(ValueError):
            confirm_production_operation("delete", 0)


class TestChooseOption:
    """choose_option: pick one of a few words, or skip."""

    @staticmethod
    def _choose(answers):
        from src.deletepy.utils.display_utils import choose_option

        with patch("builtins.input", side_effect=answers) as mock_input:
            result = choose_option("Which environment?", ["dev", "prod"])
        return result, mock_input

    @pytest.mark.parametrize(("answer", "expected"), [("prod", "prod"), ("DEV", "dev")])
    def test_a_choice_is_returned_in_lower_case(self, answer, expected):
        result, _ = self._choose([answer])
        assert result == expected

    @pytest.mark.parametrize("answers", [[""], EOFError, KeyboardInterrupt])
    def test_empty_or_closed_input_skips(self, answers):
        result, _ = self._choose(answers)
        assert result is None

    def test_unknown_answer_asks_again(self, capsys):
        result, mock_input = self._choose(["staging", "dev"])
        assert result == "dev"
        assert mock_input.call_count == 2
        assert "dev, prod" in capsys.readouterr().out
