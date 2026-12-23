"""Click-based CLI entry point for DeletePy Auth0 User Management Tool."""

import functools
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import click

from deletepy.cli.commands import OperationHandler
from deletepy.core.exceptions import AuthConfigError
from deletepy.operations.user_ops import UserOperationOptions
from deletepy.utils.display_utils import RED, RESET, YELLOW
from deletepy.utils.logging_utils import setup_logging
from deletepy.utils.rich_utils import install_rich_tracebacks


def _configure_logging(verbose: int, quiet: bool) -> None:
    """Configure logging based on verbosity flags."""
    if quiet:
        level = logging.ERROR
    elif verbose == 0:
        level = logging.WARNING
    elif verbose == 1:
        level = logging.INFO
    else:
        level = logging.DEBUG
    setup_logging(level=logging.getLevelName(level))


def common_options(f: Callable[..., Any]) -> Callable[..., Any]:
    """Decorator to add common verbosity options to commands."""

    @click.option(
        "-v", "--verbose", count=True, help="Increase verbosity (-v, -vv, -vvv)"
    )
    @click.option("-q", "--quiet", is_flag=True, help="Suppress non-error output")
    @functools.wraps(f)
    def wrapper(*args: Any, verbose: int, quiet: bool, **kwargs: Any) -> Any:
        # Only configure logging if flags were explicitly provided,
        # otherwise keep group-level settings from cli()
        if verbose != 0 or quiet:
            _configure_logging(verbose, quiet)
        return f(*args, **kwargs)

    return cast(Callable[..., Any], wrapper)


@click.group(invoke_without_command=True)
@click.option("-v", "--verbose", count=True, help="Increase verbosity (-v, -vv, -vvv)")
@click.option("-q", "--quiet", is_flag=True, help="Suppress non-error output")
@click.pass_context
def cli(ctx: click.Context, verbose: int, quiet: bool) -> None:
    """DeletePy - Auth0 User Management Tool for bulk operations."""
    _configure_logging(verbose, quiet)

    # Store verbosity in context for subcommands to access if needed
    ctx.ensure_object(dict)
    ctx.obj["verbose"] = verbose
    ctx.obj["quiet"] = quiet

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@cli.command()
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option("--test-api", is_flag=True, help="Test API access")
@common_options
def doctor(env: str, test_api: bool) -> None:
    """Test Auth0 credentials and API access."""
    try:
        handler = OperationHandler()
        success = handler.handle_doctor(env, test_api)
        if not success:
            sys.exit(1)
    except AuthConfigError as e:
        click.echo(f"Authentication configuration error: {e}", err=True)
        sys.exit(1)


@cli.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@common_options
def check_unblocked(input_file: str, env: str) -> None:
    """Check if specified users are unblocked."""
    handler = OperationHandler()
    handler.handle_check_unblocked(Path(input_file), env)


def _validate_domains(
    _ctx: click.Context, _param: click.Parameter, domains: tuple[str, ...]
) -> tuple[str, ...]:
    """Refuse a malformed domain. It would never match, so nothing would be blocked."""
    from deletepy.operations.domain_ops import validate_domain_format

    for domain in domains:
        if not validate_domain_format(domain):
            raise click.BadParameter(f"'{domain}' is not a domain such as example.com")
    return domains


@cli.command()
@click.argument("input_file", type=click.Path(exists=True))
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option(
    "--allowed",
    multiple=True,
    callback=_validate_domains,
    metavar="DOMAIN",
    help="Allowed domain. Every other domain counts as blocked. Can be repeated",
)
@click.option(
    "--blocked",
    multiple=True,
    callback=_validate_domains,
    metavar="DOMAIN",
    help="Blocked domain. Can be repeated",
)
@common_options
def check_domains(
    input_file: str, env: str, allowed: tuple[str, ...], blocked: tuple[str, ...]
) -> None:
    """Check users' email domains against a list of allowed or blocked domains.

    The input file can contain user IDs and email addresses.
    """
    if not allowed and not blocked:
        raise click.UsageError("Give at least one --allowed or --blocked domain.")
    handler = OperationHandler()
    handler.handle_check_domains(Path(input_file), env, [*allowed], [*blocked])


@cli.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option("--connection", help="Filter by connection type")
@common_options
def export_last_login(input_file: str, env: str, connection: str | None) -> None:
    """Export user last_login data to CSV."""
    handler = OperationHandler()
    handler.handle_export_last_login(Path(input_file), env, connection)


@cli.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@common_options
def fetch_emails(input_file: str, env: str) -> None:
    """Fetch email addresses for given user IDs and export to CSV."""
    handler = OperationHandler()
    handler.handle_fetch_emails(Path(input_file), env)


@cli.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option(
    "--dry-run", is_flag=True, help="Preview what would happen without executing"
)
@click.option(
    "--provider",
    help=(
        "Only match identities of this provider, e.g. facebook or google-oauth2. "
        "Without it, an ID can match accounts at several providers"
    ),
)
@common_options
def unlink_social_ids(
    input_file: str, env: str, dry_run: bool, provider: str | None
) -> None:
    """Unlink social identities from Auth0 users and delete detached accounts."""
    handler = OperationHandler()
    handler.handle_unlink_social_ids(Path(input_file), env, dry_run, provider)


@cli.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True),
    default="ids.csv",
)
@click.argument("env", type=click.Choice(["dev", "prod"]), required=False)
@click.option(
    "--output-type",
    type=click.Choice(["username", "email", "user_id"]),
    default="user_id",
    help="Type of output desired",
)
@common_options
def cleanup_csv(input_file: str, env: str | None, output_type: str) -> None:
    """Process CSV file and extract/convert user identifiers."""
    from deletepy.utils.csv_utils import (
        clean_identifier_file,
        write_identifiers_to_file,
    )

    try:
        identifiers, unresolved = clean_identifier_file(
            filename=str(Path(input_file)), env=env, output_type=output_type
        )
        if identifiers:
            output_file = f"cleaned_{Path(input_file).name}"
            success = write_identifiers_to_file(identifiers, output_file)
            if success and unresolved:
                click.echo(f"Wrote {len(identifiers)} identifiers to {output_file}")
                sys.exit(1)
            elif success:
                click.echo(
                    f"Successfully processed {len(identifiers)} identifiers to {output_file}"
                )
            else:
                click.echo(f"Error writing output file: {output_file}")
                sys.exit(1)
        else:
            click.echo("No identifiers found in input file")
            sys.exit(1)
    except Exception as e:
        click.echo(f"Error processing CSV file: {e}")
        sys.exit(1)


@cli.group()
def users() -> None:
    """User management operations."""


@users.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option(
    "--dry-run", is_flag=True, help="Preview what would happen without executing"
)
@click.option(
    "--rotate-password",
    is_flag=True,
    help="Also set a new random password for each user, before sessions are revoked",
)
@click.option(
    "--force-otp",
    is_flag=True,
    help=(
        "Also attempt to set app_metadata.requiresAdditionalVerification=true "
        "on each user (best-effort; failures are reported, not fatal)"
    ),
)
@common_options
def block(
    input_file: str, env: str, dry_run: bool, rotate_password: bool, force_otp: bool
) -> None:
    """Block the specified users."""
    handler = OperationHandler()
    handler.handle_user_operations(
        Path(input_file),
        env,
        "block",
        dry_run,
        UserOperationOptions(rotate_password=rotate_password, force_otp=force_otp),
    )


@users.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option(
    "--dry-run", is_flag=True, help="Preview what would happen without executing"
)
@click.option(
    "--force-otp",
    is_flag=True,
    help="Not valid for delete (the users are removed); rejected if passed",
)
@common_options
def delete(input_file: str, env: str, dry_run: bool, force_otp: bool) -> None:
    """Delete the specified users."""
    # Rejected here rather than accepted-and-ignored: a warning printed once the
    # batch is already running arrives after the operator has typed the
    # production confirmation phrase.
    if force_otp:
        raise click.UsageError(
            "--force-otp has no effect for delete (the users are removed)."
        )

    handler = OperationHandler()
    handler.handle_user_operations(Path(input_file), env, "delete", dry_run)


@users.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option(
    "--dry-run", is_flag=True, help="Preview what would happen without executing"
)
@click.option(
    "--rotate-password",
    is_flag=True,
    help="Also set a new random password for each user, before sessions are revoked",
)
@click.option(
    "--force-otp",
    is_flag=True,
    help=(
        "Also attempt to set app_metadata.requiresAdditionalVerification=true "
        "on each user (best-effort; failures are reported, not fatal)"
    ),
)
@common_options
def revoke_grants_only(
    input_file: str, env: str, dry_run: bool, rotate_password: bool, force_otp: bool
) -> None:
    """Revoke grants and sessions for the specified users."""
    handler = OperationHandler()
    handler.handle_user_operations(
        Path(input_file),
        env,
        "revoke-grants-only",
        dry_run,
        UserOperationOptions(rotate_password=rotate_password, force_otp=force_otp),
    )


@users.command()
@click.argument(
    "input_file",
    type=click.Path(exists=True, file_okay=True, dir_okay=False, readable=True),
)
@click.argument("env", type=click.Choice(["dev", "prod"]), default="dev")
@click.option(
    "--dry-run", is_flag=True, help="Preview what would happen without executing"
)
@common_options
def rotate_password(input_file: str, env: str, dry_run: bool) -> None:
    """Set a new random password for the specified users.

    The new passwords are not shown or saved, so users must reset their
    password to log in again. Users without a database account are skipped.

    This does not revoke sessions or grants. To do that too, use
    revoke-grants-only --rotate-password.
    """
    handler = OperationHandler()
    handler.handle_user_operations(Path(input_file), env, "rotate-password", dry_run)


@cli.group()
def checkpoint() -> None:
    """Checkpoint management operations."""


@checkpoint.command()
@click.option(
    "--operation-type",
    type=click.Choice(
        [
            "export-last-login",
            "fetch-emails",
            "batch-delete",
            "batch-block",
            "batch-revoke-grants",
            "batch-rotate-password",
            "social-unlink",
            "check-unblocked",
            "check-domains",
        ]
    ),
    help="Filter by operation type",
)
@click.option(
    "--status",
    type=click.Choice(["active", "completed", "failed", "cancelled"]),
    help="Filter by checkpoint status",
)
@click.option("--env", type=click.Choice(["dev", "prod"]), help="Filter by environment")
@click.option("--details", is_flag=True, help="Show detailed checkpoint information")
@common_options
def list(
    operation_type: str | None, status: str | None, env: str | None, details: bool
) -> None:
    """List all checkpoints with optional filters."""
    handler = OperationHandler()
    handler.handle_list_checkpoints(operation_type, status, env, details)


@checkpoint.command()
@click.argument("checkpoint_id", type=str)
@click.option(
    "--input-file",
    type=click.Path(exists=True),
    help="Replace the remaining items with the ones in this file (asks first)",
)
@common_options
def resume(checkpoint_id: str, input_file: str | None) -> None:
    """Resume an operation from a checkpoint."""
    handler = OperationHandler()
    handler.handle_resume_checkpoint(
        checkpoint_id, Path(input_file) if input_file else None
    )


@checkpoint.command()
@click.option(
    "--all", "clean_all", is_flag=True, help="Clean all checkpoints (use with caution)"
)
@click.option("--failed", is_flag=True, help="Clean only failed checkpoints")
@click.option("--completed", is_flag=True, help="Clean all completed checkpoints")
@click.option(
    "--days-old",
    type=int,
    default=30,
    help="Clean checkpoints older than specified days (default: 30)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Preview what would be cleaned without actually deleting",
)
@common_options
def clean(
    clean_all: bool, failed: bool, completed: bool, days_old: int, dry_run: bool
) -> None:
    """Clean up old, failed, or completed checkpoints."""
    handler = OperationHandler()
    handler.handle_clean_checkpoints(clean_all, failed, completed, days_old, dry_run)


@checkpoint.command()
@click.argument("checkpoint_id", type=str)
@click.option("--confirm", is_flag=True, help="Skip confirmation prompt")
@common_options
def delete_checkpoint(checkpoint_id: str, confirm: bool) -> None:
    """Delete a specific checkpoint."""
    handler = OperationHandler()
    handler.handle_delete_checkpoint(checkpoint_id, confirm)


@checkpoint.command()
@click.argument("checkpoint_id", type=str)
@common_options
def details(checkpoint_id: str) -> None:
    """Show detailed information about a specific checkpoint."""
    handler = OperationHandler()
    handler.handle_checkpoint_details(checkpoint_id)


def main() -> None:
    """Main entry point for the CLI application."""
    try:
        # Enable pretty tracebacks
        install_rich_tracebacks()
        cli()
    except KeyboardInterrupt:
        click.echo(f"\n{YELLOW}Operation interrupted by user.{RESET}")
        sys.exit(1)
    except Exception as e:
        click.echo(f"{RED}Unexpected error: {e}{RESET}", err=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
