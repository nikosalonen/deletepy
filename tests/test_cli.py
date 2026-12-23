"""Tests for CLI functionality."""

import os
import tempfile
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest
from click.testing import CliRunner

from src.deletepy.cli.commands import OperationHandler
from src.deletepy.cli.main import cli
from src.deletepy.operations.user_ops import UserOperationOptions


class TestCLIMain:
    """Test main CLI functionality."""

    def test_cli_help(self):
        """Test CLI help output."""
        runner = CliRunner()
        result = runner.invoke(cli, ["--help"])

        assert result.exit_code == 0
        assert "DeletePy - Auth0 User Management Tool" in result.output
        assert "doctor" in result.output
        assert "users" in result.output

    def test_cli_no_command(self):
        """Test CLI with no command shows help."""
        runner = CliRunner()
        result = runner.invoke(cli, [])

        assert result.exit_code == 0
        assert "DeletePy - Auth0 User Management Tool" in result.output

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_doctor_command(self, mock_handler_class):
        """Test doctor command."""
        mock_handler = MagicMock()
        mock_handler.handle_doctor.return_value = True
        mock_handler_class.return_value = mock_handler

        runner = CliRunner()
        result = runner.invoke(cli, ["doctor", "dev"])

        assert result.exit_code == 0
        mock_handler.handle_doctor.assert_called_once_with("dev", False)

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_doctor_command_with_api_test(self, mock_handler_class):
        """Test doctor command with API test."""
        mock_handler = MagicMock()
        mock_handler.handle_doctor.return_value = True
        mock_handler_class.return_value = mock_handler

        runner = CliRunner()
        result = runner.invoke(cli, ["doctor", "dev", "--test-api"])

        assert result.exit_code == 0
        mock_handler.handle_doctor.assert_called_once_with("dev", True)

    def test_users_subcommand_help(self):
        """Test users subcommand help."""
        runner = CliRunner()
        result = runner.invoke(cli, ["users", "--help"])

        assert result.exit_code == 0
        assert "User management operations" in result.output
        assert "block" in result.output
        assert "delete" in result.output
        assert "revoke-grants-only" in result.output

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_check_unblocked_command(self, mock_handler_class):
        """Test check-unblocked command."""
        mock_handler = MagicMock()
        mock_handler_class.return_value = mock_handler

        # Create temporary file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("user1\nuser2\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(cli, ["check-unblocked", temp_path, "dev"])

            assert result.exit_code == 0
            mock_handler.handle_check_unblocked.assert_called_once()
            args = mock_handler.handle_check_unblocked.call_args[0]
            assert isinstance(args[0], Path)
            assert args[1] == "dev"
        finally:
            os.unlink(temp_path)

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_export_last_login_command(self, mock_handler_class):
        """Test export-last-login command."""
        mock_handler = MagicMock()
        mock_handler_class.return_value = mock_handler

        # Create temporary file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("user1@example.com\nuser2@example.com\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(
                cli, ["export-last-login", temp_path, "dev", "--connection", "auth0"]
            )

            assert result.exit_code == 0
            mock_handler.handle_export_last_login.assert_called_once()
            args = mock_handler.handle_export_last_login.call_args[0]
            assert isinstance(args[0], Path)
            assert args[1] == "dev"
            assert args[2] == "auth0"  # connection parameter
        finally:
            os.unlink(temp_path)

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_users_block_command(self, mock_handler_class):
        """Test users block command."""
        mock_handler = MagicMock()
        mock_handler_class.return_value = mock_handler

        # Create temporary file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("auth0|123\nauth0|456\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(cli, ["users", "block", temp_path, "dev"])

            assert result.exit_code == 0
            mock_handler.handle_user_operations.assert_called_once()
            args = mock_handler.handle_user_operations.call_args[0]
            assert isinstance(args[0], Path)
            assert args[1] == "dev"
            assert args[2] == "block"
        finally:
            os.unlink(temp_path)

    @staticmethod
    def _resolve_options(call):
        """Extract the UserOperationOptions from a handle_user_operations call.

        Positional: handle_user_operations(input_file, env, operation, dry_run,
        options).
        """
        if "options" in call.kwargs:
            return call.kwargs["options"]
        return call.args[4]

    @pytest.mark.parametrize(
        ("command", "operation"),
        [("block", "block"), ("revoke-grants-only", "revoke-grants-only")],
    )
    @pytest.mark.parametrize(
        ("flags", "expected_rotate", "expected_otp"),
        [
            ([], False, False),
            (["--force-otp"], False, True),
            (["--rotate-password"], True, False),
            (["--rotate-password", "--force-otp"], True, True),
        ],
    )
    @patch("src.deletepy.cli.main.OperationHandler")
    def test_users_modifier_flags_wired(
        self,
        mock_handler_class,
        flags,
        expected_rotate,
        expected_otp,
        command,
        operation,
    ):
        """Both modifier flags reach the handler for block/revoke-grants-only.

        Asserting both flags together pins their order: swapping
        rotate_password and force_otp fails the mixed cases.
        """
        mock_handler = MagicMock()
        mock_handler_class.return_value = mock_handler

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("auth0|123\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(cli, ["users", command, temp_path, "dev", *flags])

            assert result.exit_code == 0
            mock_handler.handle_user_operations.assert_called_once()
            call = mock_handler.handle_user_operations.call_args
            assert call.args[2] == operation
            options = self._resolve_options(call)
            assert options.rotate_password is expected_rotate
            assert options.force_otp is expected_otp
        finally:
            os.unlink(temp_path)

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_users_delete_rejects_force_otp(self, mock_handler_class):
        """delete --force-otp is rejected before any work happens.

        The flag is inert for delete, and a warning printed once the batch is
        running would arrive after the prod confirmation phrase was typed.
        """
        mock_handler = MagicMock()
        mock_handler_class.return_value = mock_handler

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("auth0|123\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(
                cli, ["users", "delete", temp_path, "dev", "--force-otp"]
            )

            assert result.exit_code == 2
            assert "no effect for delete" in result.output
            mock_handler.handle_user_operations.assert_not_called()
        finally:
            os.unlink(temp_path)

    @patch("src.deletepy.cli.main.OperationHandler")
    def test_users_delete_without_force_otp_proceeds(self, mock_handler_class):
        """delete still works normally when --force-otp is absent."""
        mock_handler = MagicMock()
        mock_handler_class.return_value = mock_handler

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("auth0|123\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(cli, ["users", "delete", temp_path, "dev"])

            assert result.exit_code == 0
            mock_handler.handle_user_operations.assert_called_once()
            assert mock_handler.handle_user_operations.call_args.args[2] == "delete"
        finally:
            os.unlink(temp_path)


class TestOperationHandler:
    """Test OperationHandler class."""

    def test_operation_handler_init(self):
        """Test OperationHandler initialization."""
        handler = OperationHandler()
        assert handler is not None

    @patch("src.deletepy.cli.commands.create_client_from_token")
    @patch("src.deletepy.cli.commands.get_access_token")
    @patch("src.deletepy.cli.commands.get_base_url")
    def test_setup_auth_and_files(
        self, mock_get_base_url, mock_get_token, mock_create_client
    ):
        """Test _setup_auth_and_files helper method."""
        mock_get_base_url.return_value = "https://test.auth0.com"
        mock_get_token.return_value = "test_token"
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client

        # Create temporary file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("user1\nuser2\nuser3\n")
            temp_path = Path(temp.name)

        try:
            handler = OperationHandler()
            client, user_ids = handler._setup_auth_and_files(temp_path, "dev")

            assert client is mock_client
            assert len(user_ids) == 3
            assert user_ids == ["user1", "user2", "user3"]
            mock_create_client.assert_called_once_with(
                "test_token", "https://test.auth0.com", "dev", token_provider=ANY
            )
        finally:
            os.unlink(temp_path)

    def test_get_operation_display_name(self):
        """Test _get_operation_display_name helper method."""
        handler = OperationHandler()

        assert handler._get_operation_display_name("block") == "Blocking users"
        assert handler._get_operation_display_name("delete") == "Deleting users"
        assert (
            handler._get_operation_display_name("revoke-grants-only")
            == "Revoking grants and sessions"
        )
        assert handler._get_operation_display_name("unknown") == "Processing users"

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    def test_confirm_production_operation(self, mock_confirm):
        """Test _confirm_production_operation helper method."""
        mock_confirm.return_value = True

        handler = OperationHandler()
        result = handler._confirm_production_operation("delete", 10)

        assert result is True
        mock_confirm.assert_called_once_with("delete", 10, False, False, tenant=None)

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    def test_confirm_production_operation_unpacks_options_in_order(self, mock_confirm):
        """Options are unpacked as (rotate_password, force_otp), not swapped."""
        mock_confirm.return_value = True

        handler = OperationHandler()
        result = handler._confirm_production_operation(
            "block", 10, UserOperationOptions(rotate_password=False, force_otp=True)
        )

        assert result is True
        mock_confirm.assert_called_once_with("block", 10, False, True, tenant=None)

    @patch("src.deletepy.cli.commands.get_user_email")
    def test_fetch_user_emails(self, mock_get_email):
        """Test _fetch_user_emails helper method."""
        mock_get_email.side_effect = [
            "user1@example.com",
            "user2@example.com",
            None,  # User without email
        ]

        mock_client = MagicMock()

        handler = OperationHandler()
        emails, skipped, failed = handler._fetch_user_emails(
            ["auth0|123", "auth0|456", "auth0|789"],
            mock_client,
        )

        assert emails == ["user1@example.com", "user2@example.com"]
        assert skipped == ["auth0|789 (no such user, or no email)"]
        assert failed == []

    def test_calculate_export_parameters(self):
        """Test _calculate_export_parameters helper method."""
        handler = OperationHandler()

        with (
            patch(
                "src.deletepy.utils.request_utils.get_optimal_batch_size"
            ) as mock_batch,
            patch(
                "src.deletepy.utils.request_utils.get_estimated_processing_time"
            ) as mock_time,
        ):
            mock_batch.return_value = 50
            mock_time.return_value = 10.5

            batch_size, estimated_time = handler._calculate_export_parameters(100)

            assert batch_size == 50
            assert estimated_time == 10.5
            mock_batch.assert_called_once_with(100)
            mock_time.assert_called_once_with(100, 50)

    @patch("src.deletepy.cli.commands.get_user_id_from_email")
    def test_resolve_user_identifier_enterprise_id_with_at_sign(self, mock_get_user_id):
        """An enterprise user ID that ends in an email is used as a user ID."""
        handler = OperationHandler()
        invalid_user_ids: list[str] = []

        result = handler._resolve_user_identifier(
            "samlp|corp|john@example.com", MagicMock(), {}, [], invalid_user_ids
        )

        assert result == "samlp|corp|john@example.com"
        assert invalid_user_ids == []
        mock_get_user_id.assert_not_called()

    @patch("src.deletepy.utils.validators.InputValidator.validate_email_comprehensive")
    @patch("src.deletepy.cli.commands.get_user_id_from_email")
    def test_resolve_user_identifier_email(self, mock_get_user_id, mock_validate_email):
        """Test _resolve_user_identifier with email input."""
        from src.deletepy.utils.validators import ValidationResult

        mock_validate_email.return_value = ValidationResult(is_valid=True)
        mock_get_user_id.return_value = ["auth0|123"]

        mock_client = MagicMock()

        handler = OperationHandler()
        multiple_users = {}
        not_found_users = []
        invalid_user_ids = []

        result = handler._resolve_user_identifier(
            "user@example.com",
            mock_client,
            multiple_users,
            not_found_users,
            invalid_user_ids,
        )

        assert result == "auth0|123"
        assert len(multiple_users) == 0
        assert len(not_found_users) == 0
        assert len(invalid_user_ids) == 0

    @patch("src.deletepy.utils.validators.InputValidator.validate_email_comprehensive")
    def test_resolve_user_identifier_invalid_email(self, mock_validate_email):
        """Test _resolve_user_identifier with invalid email input."""
        from src.deletepy.utils.validators import ValidationResult

        mock_validate_email.return_value = ValidationResult(
            is_valid=False, error_message="Invalid email format"
        )

        mock_client = MagicMock()

        handler = OperationHandler()
        multiple_users = {}
        not_found_users = []
        invalid_user_ids = []

        result = handler._resolve_user_identifier(
            "invalid@email",
            mock_client,
            multiple_users,
            not_found_users,
            invalid_user_ids,
        )

        assert result is None
        assert len(invalid_user_ids) == 1
        assert "invalid@email" in invalid_user_ids[0]
        assert "Invalid email format" in invalid_user_ids[0]

    @patch("src.deletepy.utils.validators.InputValidator.validate_email_comprehensive")
    @patch("src.deletepy.cli.commands.get_user_id_from_email")
    def test_resolve_user_identifier_multiple_users(
        self, mock_get_user_id, mock_validate_email
    ):
        """Test _resolve_user_identifier with email that has multiple users."""
        from src.deletepy.utils.validators import ValidationResult

        mock_validate_email.return_value = ValidationResult(is_valid=True)
        mock_get_user_id.return_value = ["auth0|123", "google-oauth2|456"]

        mock_client = MagicMock()

        handler = OperationHandler()
        multiple_users = {}
        not_found_users = []
        invalid_user_ids = []

        result = handler._resolve_user_identifier(
            "user@example.com",
            mock_client,
            multiple_users,
            not_found_users,
            invalid_user_ids,
        )

        assert result is None
        assert "user@example.com" in multiple_users
        assert multiple_users["user@example.com"] == ["auth0|123", "google-oauth2|456"]

    @patch(
        "src.deletepy.utils.validators.InputValidator.validate_auth0_user_id_enhanced"
    )
    def test_resolve_user_identifier_auth0_id(self, mock_validate_user_id):
        """Test _resolve_user_identifier with Auth0 user ID."""
        from src.deletepy.utils.validators import ValidationResult

        mock_validate_user_id.return_value = ValidationResult(is_valid=True)

        mock_client = MagicMock()

        handler = OperationHandler()
        multiple_users = {}
        not_found_users = []
        invalid_user_ids = []

        result = handler._resolve_user_identifier(
            "auth0|123456",
            mock_client,
            multiple_users,
            not_found_users,
            invalid_user_ids,
        )

        assert result == "auth0|123456"
        mock_validate_user_id.assert_called_once_with("auth0|123456")

    @patch(
        "src.deletepy.utils.validators.InputValidator.validate_auth0_user_id_enhanced"
    )
    def test_resolve_user_identifier_invalid_id(self, mock_validate_user_id):
        """Test _resolve_user_identifier with invalid user ID."""
        from src.deletepy.utils.validators import ValidationResult

        mock_validate_user_id.return_value = ValidationResult(
            is_valid=False, error_message="Invalid format"
        )

        mock_client = MagicMock()

        handler = OperationHandler()
        multiple_users = {}
        not_found_users = []
        invalid_user_ids = []

        result = handler._resolve_user_identifier(
            "invalid_id",
            mock_client,
            multiple_users,
            not_found_users,
            invalid_user_ids,
        )

        assert result is None
        assert len(invalid_user_ids) == 1
        assert "invalid_id" in invalid_user_ids[0]
        assert "Invalid format" in invalid_user_ids[0]


class TestCLIErrorHandling:
    """Test CLI error handling."""

    def test_doctor_command_failure(self):
        """Test doctor command when operation fails."""
        with patch("src.deletepy.cli.main.OperationHandler") as mock_handler_class:
            mock_handler = MagicMock()
            mock_handler.handle_doctor.return_value = False
            mock_handler_class.return_value = mock_handler

            runner = CliRunner()
            result = runner.invoke(cli, ["doctor", "dev"])

            assert result.exit_code == 1

    def test_nonexistent_file(self):
        """Test command with nonexistent file."""
        runner = CliRunner()
        result = runner.invoke(cli, ["check-unblocked", "/nonexistent/file.txt", "dev"])

        assert result.exit_code == 2  # Click error for invalid path
        assert "does not exist" in result.output or "Invalid value" in result.output

    def test_invalid_environment(self):
        """Test command with invalid environment."""
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("user1\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(cli, ["check-unblocked", temp_path, "invalid_env"])

            assert result.exit_code == 2  # Click error for invalid choice
            assert "Invalid value" in result.output
        finally:
            os.unlink(temp_path)


class TestCLIIntegration:
    """Integration tests for CLI functionality."""

    @patch("deletepy.core.config.check_env_file")
    @patch("deletepy.core.auth.doctor")
    def test_doctor_integration(self, mock_doctor, mock_check_env):
        """Test doctor command integration."""
        mock_doctor.return_value = {"success": True}

        runner = CliRunner()
        result = runner.invoke(cli, ["doctor", "dev"])

        assert result.exit_code == 0
        mock_check_env.assert_called_once()
        mock_doctor.assert_called_once_with("dev", False)

    @patch("deletepy.cli.commands.create_client_from_token")
    @patch("deletepy.cli.commands.get_access_token")
    @patch("deletepy.cli.commands.get_base_url")
    @patch("deletepy.cli.commands.check_unblocked_users_with_checkpoints")
    def test_check_unblocked_integration(
        self,
        mock_check_unblocked,
        mock_get_base_url,
        mock_get_token,
        mock_create_client,
    ):
        """Test check-unblocked command integration."""
        mock_get_base_url.return_value = "https://test.auth0.com"
        mock_get_token.return_value = "test_token"
        mock_client = MagicMock()
        mock_create_client.return_value = mock_client
        mock_check_unblocked.return_value = None  # Completed operation

        # Create temporary file
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as temp:
            temp.write("auth0|123\nauth0|456\n")
            temp_path = temp.name

        try:
            runner = CliRunner()
            result = runner.invoke(cli, ["check-unblocked", temp_path, "dev"])

            assert result.exit_code == 0
            mock_check_unblocked.assert_called_once()
            # Verify the checkpoint-enabled function was called with user_ids and config
            call_args = mock_check_unblocked.call_args
            assert call_args[1]["user_ids"] is not None  # Check keyword arguments
            user_ids = call_args[1]["user_ids"]
            assert "auth0|123" in user_ids
            assert "auth0|456" in user_ids
        finally:
            os.unlink(temp_path)


class TestDryRunHandoff:
    """The dry-run -> confirm -> execute path must not drop modifier flags."""

    @patch("src.deletepy.cli.commands.confirm_action", return_value=True)
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_both_modifiers_survive_the_handoff(
        self, mock_batch, mock_preview, _mock_confirm
    ):
        """rotate_password used to be dropped here while force_otp survived."""
        mock_preview.return_value = MagicMock(success_count=2)
        handler = OperationHandler()
        client = MagicMock()
        client.context.env = "dev"
        options = UserOperationOptions(rotate_password=True, force_otp=True)

        handler._handle_dry_run_preview(
            ["auth0|1", "auth0|2"], client, "block", options
        )

        mock_batch.assert_called_once()
        passed = mock_batch.call_args.kwargs["options"]
        assert passed.rotate_password is True
        assert passed.force_otp is True

    @patch("src.deletepy.cli.commands.confirm_action", return_value=True)
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_both_modifier_side_effects_are_disclosed(
        self, _mock_batch, mock_preview, _mock_confirm, capsys
    ):
        """The preview exercises neither modifier, so both are called out."""
        mock_preview.return_value = MagicMock(success_count=1)
        handler = OperationHandler()
        client = MagicMock()
        client.context.env = "dev"

        handler._handle_dry_run_preview(
            ["auth0|1"],
            client,
            "block",
            UserOperationOptions(rotate_password=True, force_otp=True),
        )

        output = capsys.readouterr().out
        assert "--force-otp will additionally set" in output
        assert "--rotate-password will additionally rotate" in output

    @patch("src.deletepy.cli.commands.confirm_action", return_value=True)
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_real_operation_failure_is_not_swallowed_as_a_preview_error(
        self, mock_batch, mock_preview, _mock_confirm
    ):
        """Failures after confirmation must propagate, not exit 0 as preview errors."""
        mock_preview.return_value = MagicMock(success_count=1)
        mock_batch.side_effect = ValueError("boom")
        handler = OperationHandler()
        client = MagicMock()
        client.context.env = "dev"

        with pytest.raises(ValueError, match="boom"):
            handler._handle_dry_run_preview(["auth0|1"], client, "block", None)

    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_preview_failure_is_still_reported_and_stops(
        self, mock_batch, mock_preview
    ):
        """A genuine preview error is caught and the operation does not run."""
        mock_preview.side_effect = ValueError("preview exploded")
        handler = OperationHandler()

        with pytest.raises(SystemExit) as stopped:
            handler._handle_dry_run_preview(["auth0|1"], MagicMock(), "block", None)

        assert stopped.value.code == 1
        mock_batch.assert_not_called()


class TestProdConfirmationGaps:
    """--dry-run and checkpoint resume must not weaken the prod confirmation."""

    @patch("src.deletepy.cli.commands.confirm_action")
    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_dry_run_in_prod_uses_prod_confirmation(
        self, mock_batch, mock_preview, mock_prod_confirm, mock_confirm_action
    ):
        mock_preview.return_value = MagicMock(success_count=3)
        mock_prod_confirm.return_value = False
        client = MagicMock()
        client.context.env = "prod"
        options = UserOperationOptions(force_otp=True)

        OperationHandler()._handle_dry_run_preview(
            ["auth0|1", "auth0|2", "auth0|3"], client, "block", options
        )

        mock_prod_confirm.assert_called_once_with(
            "block", 3, False, True, tenant=client.context.domain
        )
        mock_confirm_action.assert_not_called()
        mock_batch.assert_not_called()

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_dry_run_prompt_counts_every_input_user(
        self, mock_batch, mock_preview, mock_prod_confirm
    ):
        # The preview could only resolve 1 of 3 users, but the real run
        # processes all 3, so all 3 must be disclosed.
        mock_preview.return_value = MagicMock(success_count=1)
        mock_prod_confirm.return_value = False
        client = MagicMock()
        client.context.env = "prod"

        OperationHandler()._handle_dry_run_preview(
            ["auth0|1", "auth0|2", "auth0|3"], client, "delete", None
        )

        mock_prod_confirm.assert_called_once_with(
            "delete", 3, False, False, tenant=client.context.domain
        )

    @patch("src.deletepy.cli.commands.confirm_action")
    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_dry_run_in_prod_runs_after_prod_confirmation(
        self, mock_batch, mock_preview, mock_prod_confirm, mock_confirm_action
    ):
        mock_preview.return_value = MagicMock(success_count=1)
        mock_prod_confirm.return_value = True
        client = MagicMock()
        client.context.env = "prod"
        options = UserOperationOptions(rotate_password=True)

        OperationHandler()._handle_dry_run_preview(
            ["auth0|1"], client, "delete", options
        )

        mock_confirm_action.assert_not_called()
        mock_batch.assert_called_once()
        call_kwargs = mock_batch.call_args.kwargs
        assert call_kwargs["user_ids"] == ["auth0|1"]
        assert call_kwargs["options"] == options

    @pytest.mark.parametrize("env", ["production", "Prod", ""])
    @patch("src.deletepy.cli.commands.confirm_action")
    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_dry_run_with_unknown_env_uses_prod_confirmation(
        self, mock_batch, mock_preview, mock_prod_confirm, mock_confirm_action, env
    ):
        # Any env other than "dev" gets prod credentials.
        mock_preview.return_value = MagicMock(success_count=1)
        mock_prod_confirm.return_value = False
        client = MagicMock()
        client.context.env = env

        OperationHandler()._handle_dry_run_preview(["auth0|1"], client, "block", None)

        mock_prod_confirm.assert_called_once()
        mock_confirm_action.assert_not_called()
        mock_batch.assert_not_called()

    @patch("src.deletepy.cli.commands.confirm_action", return_value=False)
    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch("src.deletepy.cli.commands.preview_user_operations")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_dry_run_in_dev_keeps_simple_confirmation(
        self, mock_batch, mock_preview, mock_prod_confirm, mock_confirm_action
    ):
        mock_preview.return_value = MagicMock(success_count=1)
        client = MagicMock()
        client.context.env = "dev"

        OperationHandler()._handle_dry_run_preview(["auth0|1"], client, "block", None)

        mock_confirm_action.assert_called_once()
        mock_prod_confirm.assert_not_called()
        mock_batch.assert_not_called()

    @staticmethod
    def _batch_checkpoint(env: str, additional_params: dict | None = None):
        from src.deletepy.models.checkpoint import CheckpointStatus, OperationType

        checkpoint = MagicMock()
        checkpoint.checkpoint_id = "cp-test"
        checkpoint.operation_type = OperationType.BATCH_BLOCK
        checkpoint.status = CheckpointStatus.FAILED
        checkpoint.is_resumable.return_value = True
        checkpoint.config.environment = env
        checkpoint.config.additional_params = additional_params or {
            "operation": "block",
            "rotate_password": True,
            "force_otp": False,
        }
        checkpoint.remaining_items = ["auth0|1", "auth0|2"]
        return checkpoint

    def _resume(self, checkpoint):
        """Resume through the real entry point with a mocked manager and client."""
        handler = OperationHandler()
        with (
            patch("src.deletepy.cli.commands.CheckpointManager") as manager_cls,
            patch.object(handler, "_create_client_for_env") as mock_client,
        ):
            manager = manager_cls.return_value
            manager.load_checkpoint.return_value = checkpoint
            manager.has_changed.return_value = False
            manager.last_checkpoint = None  # the mocked run saves nothing
            handler.handle_resume_checkpoint(checkpoint.checkpoint_id, None)
        return manager, mock_client

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_in_prod_declined_does_nothing(self, mock_batch, mock_prod_confirm):
        mock_prod_confirm.return_value = False

        manager, mock_client = self._resume(self._batch_checkpoint("prod"))

        # The persisted modifiers are the ones disclosed.
        mock_prod_confirm.assert_called_once_with("block", 2, True, False, tenant=ANY)
        # A declined resume leaves the failed checkpoint as it was.
        manager.reactivate_checkpoint.assert_not_called()
        mock_client.assert_not_called()
        mock_batch.assert_not_called()

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_in_prod_confirmed_runs(self, mock_batch, mock_prod_confirm):
        mock_prod_confirm.return_value = True

        manager, _ = self._resume(self._batch_checkpoint("prod"))

        manager.reactivate_checkpoint.assert_called_once()
        mock_batch.assert_called_once()

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_in_dev_does_not_prompt(self, mock_batch, mock_prod_confirm):
        self._resume(self._batch_checkpoint("dev"))

        mock_prod_confirm.assert_not_called()
        mock_batch.assert_called_once()

    @pytest.mark.parametrize("env", ["production", "Prod", ""])
    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_with_unknown_env_is_refused(
        self, mock_batch, mock_prod_confirm, env
    ):
        # Any env other than "dev" would get prod credentials.
        manager, mock_client = self._resume(self._batch_checkpoint(env))

        manager.reactivate_checkpoint.assert_not_called()
        mock_client.assert_not_called()
        mock_batch.assert_not_called()

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_in_prod_without_saved_params_prompts_with_defaults(
        self, mock_batch, mock_prod_confirm
    ):
        mock_prod_confirm.return_value = False
        checkpoint = self._batch_checkpoint("prod")
        checkpoint.config.additional_params = None

        self._resume(checkpoint)

        mock_prod_confirm.assert_called_once_with("block", 2, False, False, tenant=ANY)

    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_prompt_names_the_saved_operation(
        self, mock_batch, mock_prod_confirm
    ):
        # The resumed run uses the saved operation, so the prompt must name it.
        mock_prod_confirm.return_value = False

        self._resume(self._batch_checkpoint("prod", {"operation": "delete"}))

        mock_prod_confirm.assert_called_once_with("delete", 2, False, False, tenant=ANY)

    @patch(
        "src.deletepy.cli.commands.get_env_config",
        return_value={"domain": "acme.eu.auth0.com"},
    )
    @patch("src.deletepy.utils.display_utils.confirm_production_operation")
    @patch(
        "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
        return_value=None,
    )
    def test_resume_prompt_names_the_tenant(
        self, mock_batch, mock_prod_confirm, _mock_config
    ):
        # No client exists yet when resume asks, so the tenant comes from config.
        mock_prod_confirm.return_value = False

        self._resume(self._batch_checkpoint("prod"))

        assert mock_prod_confirm.call_args.kwargs["tenant"] == "acme.eu.auth0.com"


def _prod_client():
    from src.deletepy.core.auth0_client import Auth0Context

    client = MagicMock()
    client.context = Auth0Context("t", "https://acme.eu.auth0.com", "prod")
    return client


class TestUnifiedPrompts:
    """Every prompt uses the shared helpers and says "Cancelled." once."""

    def test_declined_prod_user_operation_says_cancelled_once(self, tmp_path, capsys):
        handler = OperationHandler()
        with (
            patch.object(
                handler,
                "_setup_auth_and_files",
                return_value=(_prod_client(), ["auth0|1", "auth0|2"]),
            ),
            patch("builtins.input", return_value="yes"),
            patch(
                "src.deletepy.cli.commands.batch_user_operations_with_checkpoints"
            ) as mock_batch,
        ):
            handler.handle_user_operations(tmp_path / "ids.txt", "prod", "delete")

        out = capsys.readouterr().out
        mock_batch.assert_not_called()
        assert "Delete 2 users" in out
        assert "acme.eu.auth0.com" in out
        assert out.count("Cancelled") == 1

    @pytest.mark.parametrize(
        ("handle", "lines", "summary", "runner"),
        [
            (
                "handle_export_last_login",
                ["a@example.com", "b@example.com"],
                "Export last login data for 2 users",
                "export_users_last_login_to_csv_with_checkpoints",
            ),
            (
                "handle_fetch_emails",
                ["auth0|1", "auth0|2"],
                "Fetch email addresses for 2 user IDs",
                "fetch_emails_with_checkpoints",
            ),
        ],
    )
    @pytest.mark.parametrize("confirmed", [True, False])
    def test_prod_export_shows_count_and_tenant(
        self, tmp_path, handle, lines, summary, runner, confirmed
    ):
        handler = OperationHandler()
        args = (tmp_path / "in.txt", "prod")
        if handle == "handle_export_last_login":
            args = (*args, None)
        with (
            patch.object(
                handler, "_setup_auth_and_files", return_value=(_prod_client(), lines)
            ),
            patch(
                "src.deletepy.cli.commands.confirm_in_production",
                return_value=confirmed,
            ) as mock_confirm,
            patch(
                f"src.deletepy.operations.export_ops.{runner}", return_value=None
            ) as mock_run,
            patch(f"src.deletepy.cli.commands.{runner}", mock_run, create=True),
        ):
            getattr(handler, handle)(*args)

        mock_confirm.assert_called_once()
        assert summary in mock_confirm.call_args.args[0]
        assert mock_confirm.call_args.kwargs["tenant"] == "acme.eu.auth0.com"
        assert not mock_confirm.call_args.kwargs.get("confirm_word")
        assert mock_run.called is confirmed

    def test_dev_export_does_not_prompt(self, tmp_path):
        handler = OperationHandler()
        client = MagicMock()
        client.context.env = "dev"
        with (
            patch.object(
                handler, "_setup_auth_and_files", return_value=(client, ["a@x.com"])
            ),
            patch("src.deletepy.cli.commands.confirm_in_production") as mock_confirm,
            patch(
                "src.deletepy.cli.commands.export_users_last_login_to_csv_with_checkpoints",
                return_value=None,
            ),
        ):
            handler.handle_export_last_login(tmp_path / "in.txt", "dev", None)

        mock_confirm.assert_not_called()

    @pytest.mark.parametrize(
        "command",
        [
            ["export-last-login"],
            ["fetch-emails"],
            ["unlink-social-ids"],
        ],
    )
    @patch("src.deletepy.cli.main.OperationHandler")
    def test_prod_commands_do_not_ask_before_reading_the_input(
        self, mock_handler_class, command, tmp_path
    ):
        # The handler asks once it knows the counts; an early generic
        # question would be a second prompt.
        input_file = tmp_path / "in.txt"
        input_file.write_text("x\n")

        result = CliRunner().invoke(cli, [*command, str(input_file), "prod"])

        assert result.exit_code == 0, result.output
        handler = mock_handler_class.return_value
        assert any(c for c in handler.mock_calls)

    @pytest.mark.parametrize(
        ("env", "mentions_typed"), [("dev", False), ("prod", True)]
    )
    @patch("src.deletepy.cli.commands.find_users_by_social_media_ids_with_checkpoints")
    @patch("src.deletepy.cli.commands.preview_social_unlink_operations")
    def test_social_dry_run_asks_one_question(
        self, mock_preview, mock_run, env, mentions_typed
    ):
        mock_preview.return_value = {
            "users_to_delete": 1,
            "identities_to_unlink": 2,
            "failed_ids_list": [],
        }
        mock_run.return_value = None
        with patch(
            "src.deletepy.cli.commands.confirm_action", return_value=True
        ) as mock_confirm:
            OperationHandler()._handle_social_dry_run_preview(["1"], MagicMock(), env)

        question = mock_confirm.call_args.args[0]
        assert question.startswith("Run the real unlink for 3 users now?")
        assert ("type 'unlink'" in question) is mentions_typed
        mock_run.assert_called_once()

    @patch(
        "src.deletepy.cli.commands.find_users_by_social_media_ids_with_checkpoints",
        side_effect=RuntimeError("API down"),
    )
    @patch("src.deletepy.cli.commands.confirm_action", return_value=True)
    @patch("src.deletepy.cli.commands.preview_social_unlink_operations")
    def test_social_real_run_failure_is_not_a_preview_error(
        self, mock_preview, _mock_confirm, _mock_run
    ):
        """After the user says yes, a failure must fail the command."""
        mock_preview.return_value = {
            "users_to_delete": 1,
            "identities_to_unlink": 0,
            "failed_ids_list": [],
        }

        with pytest.raises(RuntimeError, match="API down"):
            OperationHandler()._handle_social_dry_run_preview(["1"], MagicMock(), "dev")

    def test_checkpoint_questions_are_questions(self):
        handler = OperationHandler()
        checkpoint = MagicMock()
        with (
            patch("src.deletepy.cli.commands.CheckpointManager") as manager_cls,
            patch(
                "src.deletepy.cli.commands.confirm_action", return_value=False
            ) as mock_confirm,
        ):
            manager = manager_cls.return_value
            manager.load_checkpoint.return_value = checkpoint
            manager.list_checkpoints.return_value = [checkpoint, checkpoint]
            handler.handle_delete_checkpoint("cp-1", confirm=False)
            handler._clean_all_checkpoints(manager, dry_run=False)

        questions = [c.args[0] for c in mock_confirm.call_args_list]
        assert questions == ["Delete checkpoint cp-1?", "Delete all 2 checkpoints?"]
        manager.delete_checkpoint.assert_not_called()


class TestStoppedRunExitCode:
    """A batch user operation that stops before the end must not exit 0."""

    def _run_block(self, batch_result):
        handler = OperationHandler()
        with (
            patch.object(
                handler,
                "_setup_auth_and_files",
                return_value=(MagicMock(), ["auth0|1", "auth0|2"]),
            ),
            patch(
                "src.deletepy.cli.commands.batch_user_operations_with_checkpoints",
                return_value=batch_result,
            ),
        ):
            handler.handle_user_operations(Path("users.txt"), "dev", "block")

    def test_stopped_run_exits_non_zero(self, capsys):
        # SIGTERM from a supervisor or CI timeout used to look like success.
        with pytest.raises(SystemExit) as exc_info:
            self._run_block("cp-123")

        assert exc_info.value.code == 1
        output = capsys.readouterr().out
        assert "Operation stopped before completion" in output
        assert "deletepy checkpoint resume cp-123" in output

    def test_completed_run_does_not_exit(self):
        self._run_block(None)


def test_interrupted_command_line_gives_a_non_zero_exit_code():
    """A script must not take a stopped run for a finished one."""
    from src.deletepy.cli.main import main

    with (
        patch("src.deletepy.cli.main.cli", side_effect=KeyboardInterrupt),
        pytest.raises(SystemExit) as stopped,
    ):
        main()

    assert stopped.value.code == 1
