"""Command handlers for CLI operations."""

import shlex
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import NoReturn, cast

import click

from ..core.auth import get_access_token
from ..core.auth0_client import Auth0Client, create_client_from_token
from ..core.config import get_base_url, get_env_config
from ..core.exceptions import AuthConfigError, UserLookupError
from ..models.checkpoint import Checkpoint, CheckpointStatus, OperationType
from ..operations.batch_ops import (
    CheckpointOperationConfig,
    check_unblocked_users_with_checkpoints,
    find_users_by_social_media_ids_with_checkpoints,
)
from ..operations.domain_ops import check_email_domains
from ..operations.export_ops import (
    ExportWithCheckpointsConfig,
    export_users_last_login_to_csv_with_checkpoints,
)
from ..operations.preview_ops import (
    preview_social_unlink_operations,
    preview_user_operations,
)
from ..operations.user_ops import (
    UserOperationOptions,
    batch_user_operations_with_checkpoints,
    get_user_email,
    get_user_id_from_email,
)
from ..utils.auth_utils import looks_like_email
from ..utils.checkpoint_manager import CheckpointManager
from ..utils.checkpoint_utils import save_checkpoint_or_stop
from ..utils.display_utils import (
    CYAN,
    GREEN,
    RED,
    RESET,
    YELLOW,
    confirm_action,
    confirm_in_production,
    count_of,
    live_progress,
)
from ..utils.file_utils import read_user_ids_generator

_BATCH_OPERATION_NAMES = {
    OperationType.BATCH_DELETE: "delete",
    OperationType.BATCH_BLOCK: "block",
    OperationType.BATCH_REVOKE_GRANTS: "revoke-grants-only",
    OperationType.BATCH_ROTATE_PASSWORD: "rotate-password",
}


class OperationHandler:
    """Handles CLI operations for Auth0 user management.

    This class provides a centralized way to handle all Auth0 user management
    operations with proper error handling, progress tracking, and user feedback.
    """

    def __init__(self) -> None:
        """Initialize the operation handler."""

    def _create_client_for_env(self, env: str) -> Auth0Client:
        """Create an Auth0Client for the given environment.

        Args:
            env: Environment ('dev' or 'prod')

        Returns:
            Auth0Client: Authenticated client
        """
        return create_client_from_token(
            get_access_token(env),
            get_base_url(env),
            env,
            token_provider=lambda: get_access_token(env),
        )

    def _setup_auth_and_files(
        self, input_file: Path, env: str
    ) -> tuple[Auth0Client, list[str]]:
        """Setup authentication and read user files.

        Args:
            input_file: Path to input file
            env: Environment ('dev' or 'prod')

        Returns:
            tuple: (client, user_ids)

        Raises:
            Exception: If setup fails
        """
        client = self._create_client_for_env(env)
        # A repeated line would fail the second time, e.g. deleting a user twice
        user_ids = list(dict.fromkeys(read_user_ids_generator(str(input_file))))
        return client, user_ids

    def _handle_operation_error(self, error: Exception, operation_name: str) -> None:
        """Handle operation errors with consistent formatting.

        Args:
            error: The exception that occurred
            operation_name: Name of the operation that failed
        """
        click.echo(f"{RED}{operation_name} failed: {error}{RESET}", err=True)
        sys.exit(1)

    def _fetch_user_emails(
        self, user_ids: list[str], client: Auth0Client
    ) -> tuple[list[str], list[str], list[str]]:
        """Get the email address of each input line.

        Args:
            user_ids: List of Auth0 user IDs. Email addresses are used as they are.
            client: Auth0 API client

        Returns:
            tuple: (emails, skipped, failed). Skipped lines have no email
            address, failed lines could not be looked up.
        """
        click.echo(f"\n{CYAN}Fetching user emails...{RESET}")
        emails: list[str] = []
        skipped: list[str] = []
        failed: list[str] = []
        with live_progress(len(user_ids), "Fetching emails") as advance:
            for user_id in user_ids:
                try:
                    email = (
                        user_id
                        if looks_like_email(user_id)
                        else get_user_email(user_id, client)
                    )
                    if email:
                        emails.append(email)
                    else:
                        skipped.append(f"{user_id} (no such user, or no email)")
                except UserLookupError:
                    failed.append(user_id)
                except ValueError:
                    skipped.append(f"{user_id} (not a user ID)")
                advance()
        return emails, skipped, failed

    def _calculate_export_parameters(self, num_emails: int) -> tuple[int, float]:
        """Calculate optimal export parameters.

        Args:
            num_emails: Number of emails to process

        Returns:
            tuple: (batch_size, estimated_time_minutes)
        """
        from ..utils.request_utils import (
            get_estimated_processing_time,
            get_optimal_batch_size,
        )

        batch_size = get_optimal_batch_size(num_emails)
        estimated_time = get_estimated_processing_time(num_emails, batch_size)
        return batch_size, estimated_time

    def _display_export_info(
        self,
        num_emails: int,
        batch_size: int,
        estimated_time: float,
        connection: str | None,
        output_file: str,
    ) -> None:
        """Display export operation information.

        Args:
            num_emails: Number of emails to process
            batch_size: Batch size for processing
            estimated_time: Estimated processing time in minutes
            connection: Connection filter (if any)
            output_file: Output file name
        """
        click.echo(
            f"\n{CYAN}Exporting last_login data for {num_emails} users...{RESET}"
        )
        click.echo(f"Output file: {GREEN}{output_file}{RESET}")
        click.echo(f"Using batch size: {batch_size}")
        click.echo(f"Estimated processing time: {estimated_time:.1f} minutes")

        if connection:
            click.echo(f"Connection filter: {YELLOW}{connection}{RESET}")

    def _get_operation_display_name(self, operation: str) -> str:
        """Get display name for operation.

        Args:
            operation: Operation type

        Returns:
            str: Human-readable operation name
        """
        return {
            "block": "Blocking users",
            "delete": "Deleting users",
            "revoke-grants-only": "Revoking grants and sessions",
            "rotate-password": "Rotating passwords",
        }.get(operation, "Processing users")

    def _confirm_production_operation(
        self,
        operation: str,
        total_users: int,
        options: UserOperationOptions | None = None,
        tenant: str | None = None,
    ) -> bool:
        """Confirm production operation with user.

        Args:
            operation: Operation type
            total_users: Number of users to process
            options: Per-user modifiers whose side effects are disclosed in the
                confirmation prompt
            tenant: Auth0 domain the run will use, shown in the prompt

        Returns:
            bool: True if confirmed, False otherwise
        """
        from ..utils.display_utils import confirm_production_operation

        options = options or UserOperationOptions()
        return confirm_production_operation(
            operation,
            total_users,
            options.rotate_password,
            options.force_otp,
            tenant=tenant,
        )

    @staticmethod
    def _tenant_for_env(env: str) -> str | None:
        """Auth0 domain an env's credentials point at, or None if not configured.

        Used where no client exists yet, such as before a resume.
        """
        try:
            return str(get_env_config(env)["domain"])
        except AuthConfigError:
            return None

    def _resolve_user_identifier(
        self,
        user_id: str,
        client: Auth0Client,
        multiple_users: dict[str, list[str]],
        not_found_users: list[str],
        invalid_user_ids: list[str],
    ) -> str | None:
        """Resolve user identifier (email or user ID) to a valid user ID.

        Args:
            user_id: User identifier (email or Auth0 user ID)
            client: Auth0 API client
            multiple_users: Dict to store emails with multiple users
            not_found_users: List to store emails that weren't found
            invalid_user_ids: List to store invalid user IDs

        Returns:
            Optional[str]: Valid user ID if found, None if should skip
        """
        from ..utils.validators import InputValidator

        # If input looks like an email, validate and resolve to user_id
        if looks_like_email(user_id):
            # Validate email format comprehensively
            email_result = InputValidator.validate_email_comprehensive(user_id)
            if not email_result.is_valid:
                invalid_user_ids.append(
                    f"{user_id} (invalid email: {email_result.error_message})"
                )
                return None

            # Show warnings if any
            if email_result.warnings:
                from ..utils.display_utils import print_warning

                for warning in email_result.warnings:
                    print_warning(f"Email validation warning for {user_id}: {warning}")

            resolved_ids = get_user_id_from_email(user_id, client)
            if not resolved_ids:
                not_found_users.append(user_id)
                return None

            if len(resolved_ids) > 1:
                multiple_users[user_id] = resolved_ids
                return None

            return resolved_ids[0]

        # Validate Auth0 user ID format using enhanced validation
        else:
            user_id_result = InputValidator.validate_auth0_user_id_enhanced(user_id)
            if not user_id_result.is_valid:
                invalid_user_ids.append(f"{user_id} ({user_id_result.error_message})")
                return None

            # Show warnings if any
            if user_id_result.warnings:
                from ..utils.display_utils import print_warning

                for warning in user_id_result.warnings:
                    print_warning(
                        f"User ID validation warning for {user_id}: {warning}"
                    )

            return user_id

    def handle_doctor(self, env: str, test_api: bool = False) -> bool:
        """Handle doctor operation for testing Auth0 credentials.

        Args:
            env: Environment to test ('dev' or 'prod')
            test_api: Whether to test API access

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            from ..core.auth import doctor as auth_doctor
            from ..core.config import check_env_file

            check_env_file()
            result = auth_doctor(env, test_api)
            if result["success"]:
                click.echo(
                    f"{GREEN}✓ Auth0 credentials are valid for {env} environment{RESET}"
                )
                if test_api:
                    click.echo(f"{GREEN}✓ API access test successful{RESET}")
            else:
                click.echo(
                    f"{RED}✗ Auth0 credentials test failed: {result['details']}{RESET}",
                    err=True,
                )
            return cast(bool, result["success"])
        except Exception as e:
            click.echo(f"{RED}Doctor check failed: {e}{RESET}", err=True)
            return False

    def handle_check_unblocked(self, input_file: Path, env: str) -> None:
        """Handle check unblocked users operation."""
        try:
            client, user_ids = self._setup_auth_and_files(input_file, env)
            click.echo(
                f"\n{CYAN}Checking {len(user_ids)} users for blocked status...{RESET}"
            )

            # Use checkpoint-enabled operation
            manager = CheckpointManager()
            config = CheckpointOperationConfig(
                client=client, env=env, checkpoint_manager=manager
            )

            checkpoint_id = check_unblocked_users_with_checkpoints(
                user_ids=user_ids, config=config
            )
            self._exit_unless_successful(checkpoint_id, manager)

        except KeyboardInterrupt:
            click.echo(
                f"\n{YELLOW}Check unblocked operation interrupted by user.{RESET}"
            )
            sys.exit(1)
        except Exception as e:
            self._handle_operation_error(e, "Check unblocked users")

    def handle_check_domains(
        self,
        input_file: Path,
        env: str,
        allowed: list[str] | None = None,
        blocked: list[str] | None = None,
    ) -> None:
        """Handle check domains operation. Exits with 1 if any lookup failed."""
        try:
            client, user_ids = self._setup_auth_and_files(input_file, env)
            emails, skipped, failed = self._fetch_user_emails(user_ids, client)

            if emails:
                click.echo(f"\n{CYAN}Checking {len(emails)} email domains...{RESET}")
                check_email_domains(emails, allowed, blocked)
            else:
                click.echo("No valid emails found to check.")

            for title, lines in (
                ("Skipped", skipped),
                ("Users that could not be looked up", failed),
            ):
                if lines:
                    click.echo(f"\n{YELLOW}{title} ({len(lines)}):{RESET}")
                    for line in lines:
                        click.echo(f"  {line}")
            if failed:
                sys.exit(1)

        except Exception as e:
            self._handle_operation_error(e, "Check domains")

    @staticmethod
    def _valid_export_lines(lines: list[str]) -> list[str]:
        """Keep the export input lines that are usable.

        Lines that look like emails must pass email validation. Other lines
        are kept as user IDs or other identifiers.
        """
        from ..utils.validators import InputValidator, SecurityValidator

        emails = []
        for line in lines:
            sanitized_line = SecurityValidator.sanitize_user_input(line)
            if not sanitized_line:
                continue
            if not looks_like_email(sanitized_line):
                emails.append(sanitized_line)
                continue
            email_result = InputValidator.validate_email_comprehensive(sanitized_line)
            if not email_result.is_valid:
                click.echo(
                    f"{RED}Invalid email skipped: {sanitized_line} - "
                    f"{email_result.error_message}{RESET}"
                )
                continue
            emails.append(sanitized_line)
            for warning in email_result.warnings:
                click.echo(
                    f"{YELLOW}Email validation warning for {sanitized_line}: "
                    f"{warning}{RESET}"
                )
        return emails

    @staticmethod
    def _valid_user_id_lines(lines: list[str]) -> list[str]:
        """Keep the input lines that are valid Auth0 user IDs."""
        from ..utils.validators import InputValidator, SecurityValidator

        user_ids = []
        for line in lines:
            sanitized_line = SecurityValidator.sanitize_user_input(line)
            if not sanitized_line:
                continue
            result = InputValidator.validate_auth0_user_id_enhanced(sanitized_line)
            if not result.is_valid:
                click.echo(
                    f"{RED}Invalid user ID skipped: {sanitized_line} - "
                    f"{result.error_message}{RESET}"
                )
                continue
            user_ids.append(sanitized_line)
            for warning in result.warnings:
                click.echo(
                    f"{YELLOW}User ID validation warning for {sanitized_line}: "
                    f"{warning}{RESET}"
                )
        return user_ids

    @staticmethod
    def _confirm_export(
        env: str, tenant: str | None, summary: str, output_file: str
    ) -> bool:
        """Ask before reading user data from production. Dev needs no prompt."""
        if env == "dev":
            return True
        return confirm_in_production(
            summary,
            [
                "Reads user data from Auth0. Nothing in Auth0 is changed.",
                f"Writes the results to {output_file}.",
            ],
            tenant=tenant,
        )

    def handle_export_last_login(
        self, input_file: Path, env: str, connection: str | None
    ) -> None:
        """Handle export last login operation."""
        try:
            client, user_ids = self._setup_auth_and_files(input_file, env)
            emails = self._valid_export_lines(user_ids)
            if not emails:
                click.echo("No valid emails found to export.")
                return

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_file = f"users_last_login_{timestamp}.csv"
            if not self._confirm_export(
                env,
                client.context.domain,
                f"Export last login data for {count_of(len(emails), 'user')}",
                output_file,
            ):
                return

            batch_size, estimated_time = self._calculate_export_parameters(len(emails))

            # Display export information
            self._display_export_info(
                len(emails), batch_size, estimated_time, connection, output_file
            )

            # Use checkpoint-enabled operation
            manager = CheckpointManager()
            config = ExportWithCheckpointsConfig(
                client=client,
                env=env,
                connection=connection,
                output_file=output_file,
                batch_size=batch_size,
                checkpoint_manager=manager,
            )

            checkpoint_id = export_users_last_login_to_csv_with_checkpoints(
                emails=emails, config=config
            )
            self._exit_unless_successful(checkpoint_id, manager)

        except KeyboardInterrupt:
            click.echo(f"\n{YELLOW}Export operation interrupted by user.{RESET}")
            sys.exit(1)
        except Exception as e:
            self._handle_operation_error(e, "Export last login")

    def handle_fetch_emails(self, input_file: Path, env: str) -> None:
        """Handle fetch emails operation."""
        try:
            client, user_ids = self._setup_auth_and_files(input_file, env)
            validated_user_ids = self._valid_user_id_lines(user_ids)
            if not validated_user_ids:
                click.echo("No valid user IDs found to process.")
                return

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_file = f"user_emails_{timestamp}.csv"
            if not self._confirm_export(
                env,
                client.context.domain,
                f"Fetch email addresses for "
                f"{count_of(len(validated_user_ids), 'user ID')}",
                output_file,
            ):
                return

            click.echo(
                f"\n{CYAN}Fetching emails for {len(validated_user_ids)} user IDs...{RESET}"
            )
            click.echo(f"Output file: {GREEN}{output_file}{RESET}")

            # Use checkpoint-enabled operation
            from ..operations.export_ops import (
                FetchEmailsConfig,
                fetch_emails_with_checkpoints,
            )

            manager = CheckpointManager()
            config = FetchEmailsConfig(
                client=client,
                env=env,
                output_file=output_file,
                checkpoint_manager=manager,
            )

            checkpoint_id = fetch_emails_with_checkpoints(
                user_ids=validated_user_ids, config=config
            )
            self._exit_unless_successful(checkpoint_id, manager)

        except KeyboardInterrupt:
            click.echo(f"\n{YELLOW}Fetch emails operation interrupted by user.{RESET}")
            sys.exit(1)
        except Exception as e:
            self._handle_operation_error(e, "Fetch emails")

    def handle_user_operations(
        self,
        input_file: Path,
        env: str,
        operation: str,
        dry_run: bool = False,
        options: UserOperationOptions | None = None,
    ) -> None:
        """Handle a bulk operation on the users in a file, such as block."""
        options = options or UserOperationOptions()
        try:
            client, user_ids = self._setup_auth_and_files(input_file, env)
            total_users = len(user_ids)

            # Get operation display name
            operation_display = self._get_operation_display_name(operation)

            if dry_run:
                # Run dry-run preview
                self._handle_dry_run_preview(user_ids, client, operation, options)
                return

            # Any env but dev uses prod credentials, so it gets the prod prompt
            if env != "dev" and not self._confirm_production_operation(
                operation, total_users, options, tenant=client.context.domain
            ):
                return

            click.echo(f"\n{CYAN}{operation_display}...{RESET}")

            self._execute_actual_operation(user_ids, client, operation, options)

        except Exception as e:
            self._handle_operation_error(e, f"User {operation}")

    def _exit_unless_successful(
        self, checkpoint_id: str | None, manager: CheckpointManager
    ) -> None:
        """Exit with code 1 when a run stopped early or failed for some users.

        Args:
            checkpoint_id: ID returned by the operation, or None if it finished
            manager: The manager the run saved its checkpoint with
        """
        self._exit_if_stopped(checkpoint_id)
        checkpoint = manager.last_checkpoint
        if checkpoint and checkpoint.results.has_failures:
            click.echo(
                f"\n{RED}The run finished, but not every user succeeded. "
                f"Details: deletepy checkpoint details "
                f"{checkpoint.checkpoint_id}{RESET}",
                err=True,
            )
            sys.exit(1)

    def _exit_if_stopped(self, checkpoint_id: str | None) -> None:
        """Exit with code 1 when an operation stopped before the end.

        A stop (Ctrl-C or SIGTERM) or an error returns the checkpoint ID
        instead of None. Exiting 0 then would let scripts and CI treat a run
        that left users unprocessed as a success.

        Args:
            checkpoint_id: ID returned by the operation, or None if it finished
        """
        if not checkpoint_id:
            return
        click.echo(
            f"\n{YELLOW}Operation stopped before completion. Resume with:{RESET}"
        )
        click.echo(f"  deletepy checkpoint resume {checkpoint_id}")
        sys.exit(1)

    def handle_unlink_social_ids(
        self,
        input_file: Path,
        env: str,
        dry_run: bool = False,
        provider: str | None = None,
    ) -> None:
        """Handle unlink social IDs operation."""
        try:
            client, user_ids = self._setup_auth_and_files(input_file, env)

            # For social media ID search, treat input as social media IDs with validation
            from ..utils.validators import SecurityValidator

            social_ids = []
            for line in user_ids:
                sanitized_line = SecurityValidator.sanitize_user_input(line)
                if sanitized_line:
                    social_ids.append(sanitized_line)

            if not social_ids:
                click.echo("No valid social media IDs found to search.")
                return

            if dry_run:
                self._handle_social_dry_run_preview(social_ids, client, env, provider)
                return

            self._run_social_unlink(social_ids, client, env, provider)

        except KeyboardInterrupt:
            click.echo(f"\n{YELLOW}Social media ID search interrupted by user.{RESET}")
            sys.exit(1)
        except Exception as e:
            self._handle_operation_error(e, "Find social IDs")

    def _handle_dry_run_preview(
        self,
        user_ids: list[str],
        client: Auth0Client,
        operation: str,
        options: UserOperationOptions | None = None,
    ) -> None:
        """Handle dry-run preview for user operations."""
        options = options or UserOperationOptions()

        # Only the preview is guarded here. The real operation is executed
        # afterwards, outside this handler, so its failures are neither
        # mislabelled as preview errors nor swallowed into a zero exit code.
        try:
            result = preview_user_operations(
                user_ids, client, operation, show_details=True
            )
            self._print_modifier_notes(options)
        except Exception as e:
            click.echo(f"{RED}Error during dry-run preview: {e}{RESET}", err=True)
            sys.exit(1)

        failed_count = len(result.errors)
        nothing_to_do = result.success_count == 0
        self._report_preview(failed_count, len(user_ids), nothing_to_do)

        # The real run processes every input line, including ones the preview
        # could not resolve, so the prompt discloses the full count.
        if nothing_to_do or not self._confirm_after_preview(
            client, operation, len(user_ids), options
        ):
            if failed_count:
                sys.exit(1)
            return

        click.echo(f"\n{CYAN}Proceeding with actual {operation} operation...{RESET}")
        self._execute_actual_operation(user_ids, client, operation, options)

    def _print_modifier_notes(self, options: UserOperationOptions) -> None:
        """Name the side effects that the preview itself doesn't show."""
        if options.force_otp:
            click.echo(
                f"\n{YELLOW}NOTE: --force-otp will additionally set "
                f"app_metadata.requiresAdditionalVerification=true on each "
                f"processed user (not shown in the preview above).{RESET}"
            )
        if options.rotate_password:
            click.echo(
                f"\n{YELLOW}NOTE: --rotate-password will additionally rotate "
                f"each processed user's password (not shown in the preview "
                f"above).{RESET}"
            )

    def _handle_social_dry_run_preview(
        self,
        social_ids: list[str],
        client: Auth0Client,
        env: str,
        provider: str | None = None,
    ) -> None:
        """Preview a social unlink, then offer to run it for real."""
        try:
            results = preview_social_unlink_operations(
                social_ids, client, show_details=True, provider=provider
            )
        except Exception as e:
            click.echo(f"{RED}Error during dry-run preview: {e}{RESET}", err=True)
            sys.exit(1)

        failed_count = len(results["failed_ids_list"])
        affected = results["users_to_delete"] + results["identities_to_unlink"]
        self._report_preview(failed_count, len(social_ids), affected == 0)

        question = f"Run the real unlink for {count_of(affected, 'user')} now?"
        if env != "dev":
            # The real run looks the users up again and asks for the typed
            # word with the exact counts, right before it changes anything.
            question += (
                " The users are looked up again, then you type 'unlink' to confirm."
            )
        if affected == 0 or not confirm_action(question):
            if failed_count:
                sys.exit(1)
            return
        self._run_social_unlink(social_ids, client, env, provider)

    def _report_preview(
        self, failed_count: int, total_count: int, nothing_to_do: bool
    ) -> None:
        """Say how a dry run ended.

        Args:
            failed_count: Input lines that could not be looked up
            total_count: All input lines
            nothing_to_do: True if the real run would not change any user
        """
        if failed_count:
            click.echo(
                f"\n{RED}The preview is incomplete: {failed_count} of {total_count} "
                f"could not be looked up.{RESET}",
                err=True,
            )
        elif nothing_to_do:
            click.echo(f"\n{YELLOW}No users would be changed. Nothing to run.{RESET}")
        else:
            click.echo(f"\n{GREEN}Preview completed successfully!{RESET}")

    def _run_social_unlink(
        self,
        social_ids: list[str],
        client: Auth0Client,
        env: str,
        provider: str | None = None,
    ) -> None:
        """Run the real social unlink with checkpoints.

        In production it asks for confirmation itself, once the lookups have
        found what will change.
        """
        click.echo(f"\n{CYAN}Looking up users for the social unlink...{RESET}")
        manager = CheckpointManager()
        config = CheckpointOperationConfig(
            client=client, env=env, checkpoint_manager=manager
        )
        checkpoint_id = find_users_by_social_media_ids_with_checkpoints(
            social_ids=social_ids, config=config, auto_delete=True, provider=provider
        )
        self._exit_unless_successful(checkpoint_id, manager)

    def _confirm_after_preview(
        self,
        client: Auth0Client,
        operation: str,
        user_count: int,
        options: UserOperationOptions,
    ) -> bool:
        """Ask whether to run the real operation after a dry-run preview.

        Prod gets the same typed confirmation as a run without --dry-run, so
        adding --dry-run cannot turn it into a single y/N keypress. Only "dev"
        gets the y/N prompt, because every other environment gets prod
        credentials.
        """
        if client.context.env == "dev":
            return confirm_action(
                f"Run the real {operation} for {count_of(user_count, 'user')} now?"
            )
        return self._confirm_production_operation(
            operation, user_count, options, tenant=client.context.domain
        )

    def _execute_actual_operation(
        self,
        user_ids: list[str],
        client: Auth0Client,
        operation: str,
        options: UserOperationOptions | None = None,
    ) -> None:
        """Run the operation with checkpoints. Exits with 1 if any user failed."""
        env = client.context.env
        manager = CheckpointManager()

        # Use checkpoint-enabled batch operation
        checkpoint_id = batch_user_operations_with_checkpoints(
            user_ids=user_ids,
            client=client,
            operation=operation,
            env=env,
            checkpoint_manager=manager,
            options=options or UserOperationOptions(),
        )
        self._exit_unless_successful(checkpoint_id, manager)

    def _parse_operation_type(self, operation_type: str | None) -> OperationType | None:
        """Parse operation type string to enum.

        Args:
            operation_type: Operation type string to parse

        Returns:
            OperationType: Corresponding enum value or None if not found
        """
        if not operation_type:
            return None

        op_type_map = {
            "export-last-login": OperationType.EXPORT_LAST_LOGIN,
            "fetch-emails": OperationType.FETCH_EMAILS,
            "batch-delete": OperationType.BATCH_DELETE,
            "batch-block": OperationType.BATCH_BLOCK,
            "batch-revoke-grants": OperationType.BATCH_REVOKE_GRANTS,
            "batch-rotate-password": OperationType.BATCH_ROTATE_PASSWORD,
            "social-unlink": OperationType.SOCIAL_UNLINK,
            "check-unblocked": OperationType.CHECK_UNBLOCKED,
            "check-domains": OperationType.CHECK_DOMAINS,
        }
        return op_type_map.get(operation_type)

    def _parse_checkpoint_status(self, status: str | None) -> CheckpointStatus | None:
        """Parse checkpoint status string to enum.

        Args:
            status: Status string to parse

        Returns:
            CheckpointStatus: Corresponding enum value or None if not found
        """
        if not status:
            return None

        status_map = {
            "active": CheckpointStatus.ACTIVE,
            "completed": CheckpointStatus.COMPLETED,
            "failed": CheckpointStatus.FAILED,
            "cancelled": CheckpointStatus.CANCELLED,
        }
        return status_map.get(status)

    def handle_list_checkpoints(
        self,
        operation_type: str | None,
        status: str | None,
        env: str | None,
        details: bool,
    ) -> None:
        """Handle listing checkpoints."""
        try:
            manager = CheckpointManager()

            # Convert string parameters to enums
            op_type = self._parse_operation_type(operation_type)
            status_enum = self._parse_checkpoint_status(status)

            # Get checkpoints
            checkpoints = manager.list_checkpoints(
                operation_type=op_type, status=status_enum, environment=env
            )

            if not checkpoints:
                click.echo(
                    f"{YELLOW}No checkpoints found matching the criteria.{RESET}"
                )
                return

            if details:
                for checkpoint in checkpoints:
                    manager.display_checkpoint_details(checkpoint)
                    click.echo()  # Add spacing between checkpoints
            else:
                manager.display_checkpoints(checkpoints)

        except Exception as e:
            self._handle_operation_error(e, "List checkpoints")

    def handle_resume_checkpoint(
        self, checkpoint_id: str, input_file: Path | None
    ) -> None:
        """Handle resuming from a checkpoint."""
        try:
            manager = CheckpointManager()

            # Load checkpoint
            checkpoint = manager.load_checkpoint(checkpoint_id)
            if not checkpoint:
                click.echo(f"{RED}Checkpoint not found: {checkpoint_id}{RESET}")
                sys.exit(1)

            # Check if checkpoint is resumable
            if not checkpoint.is_resumable():
                click.echo(
                    f"{RED}Cannot resume checkpoint {checkpoint_id}: {checkpoint.status.value}{RESET}"
                )
                sys.exit(1)

            if input_file and not self._replace_remaining_items(checkpoint, input_file):
                return

            # Before saving, so a declined resume leaves the checkpoint as it was
            if not self._resume_is_allowed(checkpoint, has_new_items=bool(input_file)):
                return

            self._approve_checkpoint(checkpoint, manager)

            if input_file:
                save_checkpoint_or_stop(manager, checkpoint)

            # Reactivate checkpoint if it was cancelled or failed
            if checkpoint.status in (
                CheckpointStatus.CANCELLED,
                CheckpointStatus.FAILED,
            ):
                manager.reactivate_checkpoint(checkpoint)

            # Dispatch to appropriate operation
            self._dispatch_checkpoint_resume(checkpoint, manager)

        except Exception as e:
            self._handle_operation_error(e, "Resume checkpoint")

    @staticmethod
    def _approve_checkpoint(checkpoint: Checkpoint, manager: CheckpointManager) -> None:
        """Let the run use this checkpoint, or exit if its file has changed.

        Another run can save the file while the user answers the prompts, and the
        answers were not about the users that are in it now.
        """
        if manager.has_changed(checkpoint):
            click.echo(
                f"{RED}Another run changed checkpoint {checkpoint.checkpoint_id} in "
                f"the meantime, so nothing was run.{RESET} Resume it again to "
                "continue from its current state.",
                err=True,
            )
            sys.exit(1)
        manager.approved_checkpoint = checkpoint

    def _replace_remaining_items(
        self, checkpoint: Checkpoint, input_file: Path
    ) -> bool:
        """Swap the checkpoint's remaining items for the lines of a new file.

        Items that were already processed stay as they are. Nothing is saved
        here, so a declined resume leaves the checkpoint file unchanged.

        Args:
            checkpoint: The checkpoint being resumed
            input_file: File with the new items

        Returns:
            bool: True if the user confirmed the change
        """
        if checkpoint.operation_type == OperationType.SOCIAL_UNLINK:
            self._refuse_new_file_for_unlink(checkpoint, input_file)

        items = list(dict.fromkeys(read_user_ids_generator(str(input_file))))
        if checkpoint.operation_type == OperationType.EXPORT_LAST_LOGIN:
            items = self._valid_export_lines(items)
        elif checkpoint.operation_type == OperationType.FETCH_EMAILS:
            items = self._valid_user_id_lines(items)
        if not items:
            click.echo(f"{RED}No usable lines in {input_file}.{RESET}", err=True)
            sys.exit(1)

        remaining = count_of(len(checkpoint.remaining_items), "remaining item")
        if not confirm_action(
            f"Replace the {remaining} with the {len(items)} in {input_file}?"
        ):
            return False

        progress = checkpoint.progress
        checkpoint.remaining_items = items
        checkpoint.config.input_file = str(input_file)
        progress.total_items = progress.current_item + len(items)
        progress.total_batches = progress.current_batch + -(
            -len(items) // progress.batch_size
        )
        return True

    def _refuse_new_file_for_unlink(
        self, checkpoint: Checkpoint, input_file: Path
    ) -> NoReturn:
        """Exit, because an unlink run can't switch to another file.

        It has already saved the users it found for the old file. They would
        still be deleted or unlinked, even if the new file leaves them out.
        """
        provider = (checkpoint.config.additional_params or {}).get("provider")
        command = (
            f"deletepy unlink-social-ids {shlex.quote(str(input_file))} "
            f"{checkpoint.config.environment}"
        )
        if provider:
            command += f" --provider {shlex.quote(provider)}"
        click.echo(
            f"{RED}An unlink run can't be resumed with another file, because users "
            f"found for the old file would still be changed.{RESET}\n"
            f"Start a new run instead:\n  {command}",
            err=True,
        )
        sys.exit(1)

    def _resume_is_allowed(self, checkpoint: Checkpoint, has_new_items: bool) -> bool:
        """Check the checkpoint's environment and ask for the prod confirmation.

        Any environment other than "dev" gets prod credentials, so an unknown
        value is refused instead of resuming against prod without a prompt.

        Args:
            checkpoint: The checkpoint being resumed
            has_new_items: Whether its items were replaced by a new file

        Returns:
            bool: True if the resume may go ahead, False otherwise
        """
        env = checkpoint.config.environment
        if env not in ("dev", "prod"):
            click.echo(
                f"{RED}Cannot resume checkpoint {checkpoint.checkpoint_id}: "
                f"unknown environment {env!r}{RESET}"
            )
            return False

        is_batch_user_operation = checkpoint.operation_type in _BATCH_OPERATION_NAMES
        if env == "prod" and is_batch_user_operation:
            return self._confirm_resume_in_prod(checkpoint)
        if has_new_items:
            return self._confirm_new_export_items(checkpoint)
        return True

    def _confirm_new_export_items(self, checkpoint: Checkpoint) -> bool:
        """Ask before an export reads other users than the run started with.

        A resume without new items needs no prompt: the user already agreed to
        those when the run started.
        """
        count = len(checkpoint.remaining_items)
        summaries = {
            OperationType.EXPORT_LAST_LOGIN: (
                f"Export last login data for {count_of(count, 'user')}"
            ),
            OperationType.FETCH_EMAILS: (
                f"Fetch email addresses for {count_of(count, 'user ID')}"
            ),
        }
        summary = summaries.get(checkpoint.operation_type)
        if summary is None:
            return True
        env = checkpoint.config.environment
        return self._confirm_export(
            env,
            self._tenant_for_env(env),
            summary,
            checkpoint.config.output_file or "a new CSV file",
        )

    def _dispatch_checkpoint_resume(
        self, checkpoint: Checkpoint, checkpoint_manager: CheckpointManager
    ) -> None:
        """Dispatch checkpoint resume to the appropriate operation function.

        Args:
            checkpoint: The checkpoint to resume
            checkpoint_manager: Checkpoint manager instance
        """
        operation_type = checkpoint.operation_type
        checkpoint_id = checkpoint.checkpoint_id

        click.echo(
            f"{CYAN}Resuming {operation_type.value} operation from checkpoint {checkpoint_id}...{RESET}"
        )

        if operation_type == OperationType.EXPORT_LAST_LOGIN:
            self._resume_export_last_login(checkpoint, checkpoint_manager)
        elif operation_type == OperationType.FETCH_EMAILS:
            self._resume_fetch_emails(checkpoint, checkpoint_manager)
        elif operation_type == OperationType.CHECK_UNBLOCKED:
            self._resume_check_unblocked(checkpoint, checkpoint_manager)
        elif operation_type == OperationType.SOCIAL_UNLINK:
            self._resume_social_unlink(checkpoint, checkpoint_manager)
        elif operation_type in _BATCH_OPERATION_NAMES:
            self._resume_batch_user_operations(checkpoint, checkpoint_manager)
        else:
            click.echo(
                f"{RED}Resume not supported for operation type: {operation_type.value}{RESET}"
            )
            sys.exit(1)

    def _resume_export_last_login(
        self, checkpoint: Checkpoint, checkpoint_manager: CheckpointManager
    ) -> None:
        """Resume export last login operation from checkpoint.

        Args:
            checkpoint: The checkpoint to resume
            checkpoint_manager: Checkpoint manager instance
        """

        env = checkpoint.config.environment
        checkpoint_id = checkpoint.checkpoint_id

        # Handle case where output_file might be None for older checkpoints
        output_file = checkpoint.config.output_file
        if not output_file:
            # Generate a default output file for older checkpoints that lack this field
            from datetime import datetime

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_file = f"users_last_login_resumed_{timestamp}.csv"
            click.echo(
                f"{YELLOW}Warning: Checkpoint missing output_file, using: {output_file}{RESET}"
            )

        client = self._create_client_for_env(env)
        config = ExportWithCheckpointsConfig(
            client=client,
            output_file=output_file,
            connection=checkpoint.config.connection_filter,
            env=env,
            resume_checkpoint_id=checkpoint_id,
            checkpoint_manager=checkpoint_manager,
        )

        stopped_id = export_users_last_login_to_csv_with_checkpoints(
            emails=checkpoint.remaining_items,
            config=config,
        )
        self._exit_unless_successful(stopped_id, checkpoint_manager)

    def _resume_fetch_emails(
        self, checkpoint: Checkpoint, checkpoint_manager: CheckpointManager
    ) -> None:
        """Resume fetch emails operation from checkpoint.

        Args:
            checkpoint: The checkpoint to resume
            checkpoint_manager: Checkpoint manager instance
        """
        from ..operations.export_ops import (
            FetchEmailsConfig,
            fetch_emails_with_checkpoints,
        )

        env = checkpoint.config.environment
        checkpoint_id = checkpoint.checkpoint_id

        # Handle case where output_file might be None for older checkpoints
        output_file = checkpoint.config.output_file
        if not output_file:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            output_file = f"user_emails_resumed_{timestamp}.csv"
            click.echo(
                f"{YELLOW}Warning: Checkpoint missing output_file, using: {output_file}{RESET}"
            )

        client = self._create_client_for_env(env)
        config = FetchEmailsConfig(
            client=client,
            output_file=output_file,
            env=env,
            resume_checkpoint_id=checkpoint_id,
            checkpoint_manager=checkpoint_manager,
        )

        stopped_id = fetch_emails_with_checkpoints(
            user_ids=checkpoint.remaining_items,
            config=config,
        )
        self._exit_unless_successful(stopped_id, checkpoint_manager)

    def _resume_check_unblocked(
        self, checkpoint: Checkpoint, checkpoint_manager: CheckpointManager
    ) -> None:
        """Resume check unblocked users operation from checkpoint.

        Args:
            checkpoint: The checkpoint to resume
            checkpoint_manager: Checkpoint manager instance
        """

        env = checkpoint.config.environment
        checkpoint_id = checkpoint.checkpoint_id

        client = self._create_client_for_env(env)
        config = CheckpointOperationConfig(
            client=client,
            env=env,
            resume_checkpoint_id=checkpoint_id,
            checkpoint_manager=checkpoint_manager,
        )
        stopped_id = check_unblocked_users_with_checkpoints(
            user_ids=checkpoint.remaining_items, config=config
        )
        self._exit_unless_successful(stopped_id, checkpoint_manager)

    def _resume_social_unlink(
        self, checkpoint: Checkpoint, checkpoint_manager: CheckpointManager
    ) -> None:
        """Resume social unlink operation from checkpoint.

        Args:
            checkpoint: The checkpoint to resume
            checkpoint_manager: Checkpoint manager instance
        """

        env = checkpoint.config.environment
        checkpoint_id = checkpoint.checkpoint_id

        client = self._create_client_for_env(env)
        config = CheckpointOperationConfig(
            client=client,
            env=env,
            resume_checkpoint_id=checkpoint_id,
            checkpoint_manager=checkpoint_manager,
        )
        stopped_id = find_users_by_social_media_ids_with_checkpoints(
            social_ids=checkpoint.remaining_items,
            config=config,
            auto_delete=checkpoint.config.auto_delete,
        )
        self._exit_unless_successful(stopped_id, checkpoint_manager)

    def _resume_batch_user_operations(
        self, checkpoint: Checkpoint, checkpoint_manager: CheckpointManager
    ) -> None:
        """Resume batch user operations from checkpoint.

        Args:
            checkpoint: The checkpoint to resume
            checkpoint_manager: Checkpoint manager instance
        """

        env = checkpoint.config.environment
        checkpoint_id = checkpoint.checkpoint_id

        client = self._create_client_for_env(env)
        stopped_id = batch_user_operations_with_checkpoints(
            user_ids=checkpoint.remaining_items,
            client=client,
            operation=_BATCH_OPERATION_NAMES[checkpoint.operation_type],
            env=env,
            resume_checkpoint_id=checkpoint_id,
            checkpoint_manager=checkpoint_manager,
        )
        self._exit_unless_successful(stopped_id, checkpoint_manager)

    def _confirm_resume_in_prod(self, checkpoint: Checkpoint) -> bool:
        """Ask for the prod confirmation before resuming a batch user operation.

        The resumed run applies the operation and modifiers saved in the
        checkpoint, so those are the ones disclosed in the prompt.

        Args:
            checkpoint: The checkpoint being resumed

        Returns:
            bool: True if confirmed, False otherwise
        """
        params = checkpoint.config.additional_params or {}
        operation = params.get(
            "operation", _BATCH_OPERATION_NAMES[checkpoint.operation_type]
        )
        options = UserOperationOptions(
            rotate_password=params.get("rotate_password", False),
            force_otp=params.get("force_otp", False),
        )
        return self._confirm_production_operation(
            operation,
            len(checkpoint.remaining_items),
            options,
            tenant=self._tenant_for_env(checkpoint.config.environment),
        )

    def _clean_all_checkpoints(self, manager: CheckpointManager, dry_run: bool) -> None:
        """Clean all checkpoints.

        Args:
            manager: Checkpoint manager instance
            dry_run: Whether to perform a dry run
        """
        # Get all checkpoints
        checkpoints = manager.list_checkpoints()

        if not checkpoints:
            click.echo(f"{YELLOW}No checkpoints found to clean.{RESET}")
            return

        if dry_run:
            click.echo(f"{CYAN}Would delete {len(checkpoints)} checkpoints:{RESET}")
            manager.display_checkpoints(checkpoints)
            return

        if not confirm_action(
            f"Delete all {count_of(len(checkpoints), 'checkpoint')}?"
        ):
            return

        # Delete all checkpoints
        deleted_count = 0
        for checkpoint in checkpoints:
            if manager.delete_checkpoint(checkpoint.checkpoint_id):
                deleted_count += 1

        click.echo(f"{GREEN}Deleted {deleted_count} checkpoints.{RESET}")

    def _clean_failed_checkpoints(
        self, manager: CheckpointManager, dry_run: bool = False
    ) -> None:
        """Clean failed checkpoints.

        Args:
            manager: Checkpoint manager instance
            dry_run: Whether to perform a dry run
        """
        # Clean only failed checkpoints
        deleted_count = manager.clean_failed_checkpoints(dry_run)
        if dry_run and deleted_count > 0:
            click.echo(
                f"{CYAN}Would delete "
                f"{count_of(deleted_count, 'failed checkpoint')}.{RESET}"
            )
        elif deleted_count > 0:
            click.echo(f"{GREEN}Cleaned {deleted_count} failed checkpoints.{RESET}")
        else:
            click.echo(f"{YELLOW}No failed checkpoints found to clean.{RESET}")

    def _clean_completed_checkpoints(
        self, manager: CheckpointManager, dry_run: bool = False
    ) -> None:
        """Clean completed checkpoints.

        Args:
            manager: Checkpoint manager instance
            dry_run: Whether to perform a dry run
        """
        # Clean all completed checkpoints regardless of age
        deleted_count = manager.clean_completed_checkpoints(dry_run)
        if dry_run:
            if deleted_count > 0:
                click.echo(
                    f"{CYAN}Would delete {deleted_count} completed checkpoints.{RESET}"
                )
            else:
                click.echo(f"{YELLOW}No completed checkpoints found to clean.{RESET}")
        else:
            if deleted_count > 0:
                click.echo(
                    f"{GREEN}Cleaned {deleted_count} completed checkpoints.{RESET}"
                )
            else:
                click.echo(f"{YELLOW}No completed checkpoints found to clean.{RESET}")

    def _clean_old_checkpoints(
        self, manager: CheckpointManager, days_old: int, dry_run: bool
    ) -> None:
        """Clean old checkpoints.

        Args:
            manager: Checkpoint manager instance
            days_old: Number of days old to consider checkpoints for deletion
            dry_run: Whether to perform a dry run
        """
        # Clean old checkpoints
        if dry_run:
            checkpoints = manager.list_checkpoints()
            cutoff_date = datetime.now() - timedelta(days=days_old)
            old_checkpoints = [cp for cp in checkpoints if cp.created_at < cutoff_date]

            if old_checkpoints:
                click.echo(
                    f"{CYAN}Would delete {len(old_checkpoints)} checkpoints older than {days_old} days:{RESET}"
                )
                manager.display_checkpoints(old_checkpoints)
            else:
                click.echo(
                    f"{YELLOW}No checkpoints older than {days_old} days found.{RESET}"
                )
            return

        deleted_count = manager.clean_old_checkpoints(days_old)
        if deleted_count > 0:
            click.echo(f"{GREEN}Cleaned {deleted_count} old checkpoints.{RESET}")
        else:
            click.echo(f"{YELLOW}No old checkpoints found to clean.{RESET}")

    def handle_clean_checkpoints(
        self,
        clean_all: bool,
        failed: bool,
        completed: bool,
        days_old: int,
        dry_run: bool,
    ) -> None:
        """Handle cleaning checkpoints."""
        try:
            manager = CheckpointManager()

            if clean_all:
                self._clean_all_checkpoints(manager, dry_run)
            elif failed:
                self._clean_failed_checkpoints(manager, dry_run)
            elif completed:
                self._clean_completed_checkpoints(manager, dry_run)
            else:
                self._clean_old_checkpoints(manager, days_old, dry_run)

        except Exception as e:
            self._handle_operation_error(e, "Clean checkpoints")

    def handle_delete_checkpoint(self, checkpoint_id: str, confirm: bool) -> None:
        """Handle deleting a specific checkpoint."""
        try:
            manager = CheckpointManager()

            # Check if checkpoint exists
            checkpoint = manager.load_checkpoint(checkpoint_id)
            if not checkpoint:
                click.echo(f"{RED}Checkpoint not found: {checkpoint_id}{RESET}")
                return

            # Confirm deletion unless --confirm flag is used
            if not confirm:
                manager.display_checkpoint_details(checkpoint)
                if not confirm_action(f"Delete checkpoint {checkpoint_id}?"):
                    return

            # Delete the checkpoint
            if manager.delete_checkpoint(checkpoint_id):
                click.echo(
                    f"{GREEN}Checkpoint {checkpoint_id} deleted successfully.{RESET}"
                )
            else:
                click.echo(f"{RED}Failed to delete checkpoint {checkpoint_id}.{RESET}")

        except Exception as e:
            self._handle_operation_error(e, "Delete checkpoint")

    def handle_checkpoint_details(self, checkpoint_id: str) -> None:
        """Handle showing detailed checkpoint information."""
        try:
            manager = CheckpointManager()

            checkpoint = manager.load_checkpoint(checkpoint_id)
            if not checkpoint:
                click.echo(f"{RED}Checkpoint not found: {checkpoint_id}{RESET}")
                return

            manager.display_checkpoint_details(checkpoint)

        except Exception as e:
            self._handle_operation_error(e, "Show checkpoint details")
