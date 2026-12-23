"""Core user operations for Auth0 user management."""

import os
from dataclasses import dataclass
from enum import Enum
from typing import Any, cast

from ..core.auth0_client import Auth0Client
from ..core.exceptions import (
    AuthenticationError,
    FileOperationError,
    UserLookupError,
)
from ..models.checkpoint import (
    Checkpoint,
    CheckpointStatus,
    OperationType,
    ProcessingResults,
)
from ..utils.auth_utils import looks_like_email, validate_auth0_user_id
from ..utils.checkpoint_manager import CheckpointManager
from ..utils.checkpoint_utils import (
    CheckpointConfig,
    load_or_create_checkpoint,
    save_checkpoint_or_stop,
)
from ..utils.checkpoint_utils import (
    handle_checkpoint_error as _checkpoint_error_handler,
)
from ..utils.checkpoint_utils import (
    handle_checkpoint_interruption as _checkpoint_interruption_handler,
)
from ..utils.display_utils import (
    deferred_shutdown,
    graceful_shutdown,
    live_progress,
    shutdown_requested,
)
from ..utils.file_utils import safe_file_write
from ..utils.logging_utils import user_output
from ..utils.output import print_error, print_info, print_success, print_warning
from ..utils.url_utils import secure_url_encode
from ..utils.validators import SecurityValidator


class PasswordRotation(Enum):
    """Outcome of a password rotation."""

    ROTATED = "rotated"
    NO_PASSWORD = "no_password"  # social or enterprise user, nothing to rotate
    FAILED = "failed"


@dataclass(frozen=True)
class UserOperationOptions:
    """Per-user modifier flags applied alongside the primary batch operation.

    Both flags apply to block and revoke-grants-only only; neither is
    attempted for delete, where the user is removed outright. Neither gates
    the primary operation's success: a failed modifier is reported but the
    block/revoke is still counted as processed.

    force_otp is written *before* the primary operation so that a user whose
    sessions are about to be revoked cannot re-authenticate without step-up in
    the window between the two calls. The consequence is that a primary
    operation which then fails leaves the flag set on an otherwise untouched
    user; those users are reported separately as "orphaned".

    Attributes:
        rotate_password: If True, rotate user passwords during the operation
        force_otp: If True, set app_metadata.requiresAdditionalVerification=true
    """

    rotate_password: bool = False
    force_otp: bool = False


# Result lists that each batch adds to the checkpoint
_RESULT_LISTS = (
    "not_found_users",
    "invalid_user_ids",
    "force_otp_failed",
    "force_otp_orphaned",
    "rotation_failed_users",
    "users_without_database",
    "revocation_incomplete",
    "failed_users",
)

# Sessions are listed 100 per page. This only stops a cursor that never ends.
_MAX_SESSION_PAGES = 1000

# All fields must remain immutable scalars — this instance is shared across
# every call site that takes the default.
_DEFAULT_OPTIONS = UserOperationOptions()


def delete_user(user_id: str, client: Auth0Client) -> bool:
    """Delete user from Auth0.

    Args:
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        bool: True if deletion succeeded, False otherwise
    """
    print_info(f"Deleting user: {user_id}", user_id=user_id, operation="delete_user")

    # First revoke all sessions
    revoke_user_sessions(user_id, client)

    encoded_id = secure_url_encode(user_id, "user ID")
    result = client.delete_user(encoded_id)
    if result.success:
        print_success(
            f"Successfully deleted user {user_id}",
            user_id=user_id,
            operation="delete_user",
        )
        return True
    else:
        print_error(
            f"Error deleting user {user_id}: {result.error_message}",
            user_id=user_id,
            operation="delete_user",
        )
        return False


def block_user(
    user_id: str, client: Auth0Client, rotate_password: bool = False
) -> bool:
    """Block user in Auth0.

    Args:
        user_id: Auth0 user ID
        client: Auth0 API client
        rotate_password: If True, also rotate the user's password

    Returns:
        bool: True if the user was blocked and all sessions and grants were
        revoked, False otherwise
    """
    if rotate_password:
        rotate_user_password(user_id, client)
    blocked, revocation_complete = _block_user_steps(user_id, client)
    return blocked and revocation_complete


def _block_user_steps(user_id: str, client: Auth0Client) -> tuple[bool, bool]:
    """Block the user, then revoke sessions and grants.

    The block comes first. Otherwise someone who knows the password can log in
    again between the two steps and keep the new session. A failed block does
    not stop the revocation. The caller gets both results so it can report
    "blocked, but revocation incomplete" on its own.

    Returns:
        tuple[bool, bool]: (blocked, revocation_complete)
    """
    print_info(f"Blocking user: {user_id}", user_id=user_id, operation="block_user")

    encoded_id = secure_url_encode(user_id, "user ID")
    result = client.block_user(encoded_id)

    sessions_ok = revoke_user_sessions(user_id, client)
    grants_ok = revoke_user_grants(user_id, client)
    revocation_complete = sessions_ok and grants_ok

    if not result.success:
        print_error(
            f"Error blocking user {user_id}: {result.error_message}",
            user_id=user_id,
            operation="block_user",
        )
        return False, revocation_complete

    print_success(
        f"Successfully blocked user {user_id}", user_id=user_id, operation="block_user"
    )
    if not revocation_complete:
        print_warning(
            f"User {user_id} is blocked, but not all sessions or grants were "
            "revoked. Re-run to retry.",
            user_id=user_id,
            operation="block_user",
        )
    return True, revocation_complete


def set_requires_additional_verification(user_id: str, client: Auth0Client) -> bool:
    """Set app_metadata.requiresAdditionalVerification = true on a user.

    Auth0 merges app_metadata at the top level only: sibling top-level keys
    survive the PATCH, but a nested object value would replace the existing one
    wholesale. Safe here because the key written is top-level and scalar.
    See the Management API docs for PATCH /api/v2/users/{id}.

    Args:
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        bool: True if the update succeeded, False otherwise
    """
    print_info(
        f"Setting requiresAdditionalVerification for user: {user_id}",
        user_id=user_id,
        operation="set_requires_additional_verification",
    )

    # This is a best-effort modifier, so a rejected user ID must not propagate
    # out and abort the surrounding batch the way it would for a primary op.
    try:
        encoded_id = secure_url_encode(user_id, "user ID")
    except ValueError as e:
        print_error(
            f"Cannot set requiresAdditionalVerification for user {user_id}: {e}",
            user_id=user_id,
            operation="set_requires_additional_verification",
        )
        return False

    result = client.update_user(
        encoded_id, {"app_metadata": {"requiresAdditionalVerification": True}}
    )
    if result.success:
        print_success(
            f"Successfully set requiresAdditionalVerification for user {user_id}",
            user_id=user_id,
            operation="set_requires_additional_verification",
        )
        return True
    else:
        print_error(
            f"Error setting requiresAdditionalVerification for user {user_id}: "
            f"{result.error_message}",
            user_id=user_id,
            operation="set_requires_additional_verification",
        )
        return False


def get_user_id_from_email(
    email: str, client: Auth0Client, connection: str | None = None
) -> list[str] | None:
    """Fetch user_ids from Auth0 using email address. Returns list of user_ids or None if not found.

    Args:
        email: Email address to search for
        client: Auth0 API client
        connection: Optional connection filter (e.g., "google-oauth2", "auth0", "facebook")

    Returns:
        Optional[List[str]]: List of user IDs matching the email and connection filter

    Raises:
        UserLookupError: If the lookup failed, so it is unknown whether the
            user exists
    """
    # Fetch users by email
    users = _fetch_users_by_email(email, client)

    # Handle empty list consistently - return None when no users found
    if not users:
        return None

    # Extract user IDs with connection filtering
    user_ids = _extract_user_ids_from_response(users, connection, email)

    return user_ids if user_ids else None


def _fetch_users_by_email(email: str, client: Auth0Client) -> list[dict[str, Any]]:
    """Fetch users from Auth0 by email address, in any mix of cases.

    Auth0's search is case-sensitive. Database users have their email stored
    in lower case, while some social and enterprise connections keep the
    original case, so both forms are searched.

    Args:
        email: Email address to search for
        client: Auth0 API client

    Returns:
        List[Dict[str, Any]]: User objects, each user once

    Raises:
        UserLookupError: If a request failed
    """
    users = _request_users_by_email(email, client)
    if email != email.lower():
        known_ids = {user.get("user_id") for user in users}
        users += [
            user
            for user in _request_users_by_email(email.lower(), client)
            if user.get("user_id") not in known_ids
        ]
    return users


def _request_users_by_email(email: str, client: Auth0Client) -> list[dict[str, Any]]:
    """Fetch the users whose email is exactly this one.

    Raises:
        UserLookupError: If the request failed
    """
    from ..utils.logging_utils import get_logger

    logger = get_logger(__name__)

    result = client.get_users_by_email(email)
    if not result.success:
        logger.error(
            f"Error fetching user_id for email {email}: {result.error_message}",
            extra={
                "email": email,
                "operation": "get_user_id_from_email",
                "error_type": "request_failed",
            },
        )
        raise UserLookupError(f"Could not look up {email}", result.error_message)

    data = result.data
    if not isinstance(data, list):
        logger.warning(
            f"Unexpected response format for email {email}: expected list, got {type(data)}",
            extra={
                "email": email,
                "operation": "get_user_id_from_email",
                "response_type": str(type(data)),
            },
        )
        raise UserLookupError(f"Could not look up {email}", "unreadable response")

    user_count = len(data)
    log_extra = {
        "email": email,
        "operation": "get_user_id_from_email",
        "user_count": user_count,
    }
    if user_count > 0:
        logger.info(f"Found {user_count} user(s) for email {email}", extra=log_extra)
        return cast(list[dict[str, Any]], data)

    logger.info(f"No users found for email {email}", extra=log_extra)
    return []


def _extract_user_ids_from_response(
    users: list[dict[str, Any]], connection: str | None, email: str
) -> list[str]:
    """Extract user IDs from Auth0 API response with optional connection filtering.

    Args:
        users: List of user objects from Auth0 API
        connection: Optional connection filter
        email: Email address for logging purposes

    Returns:
        List[str]: List of user IDs matching the connection filter
    """
    user_ids = []
    for user in users:
        if "user_id" not in user:
            continue

        if connection:
            # Check if connection filter matches
            if _user_matches_connection(user, connection, email):
                user_ids.append(user["user_id"])
        else:
            # No connection filter, include all users
            user_ids.append(user["user_id"])

    return user_ids


def _user_matches_connection(user: dict[str, Any], connection: str, email: str) -> bool:
    """Check if user matches the specified connection filter.

    Args:
        user: User object from Auth0 API
        connection: Connection filter to match
        email: Email address for logging purposes

    Returns:
        bool: True if user matches connection, False otherwise
    """
    # Check if identities array exists in the response
    if user.get("identities") and isinstance(user["identities"], list):
        # Filter by connection using data already in the response
        user_connection = cast(str, user["identities"][0].get("connection", "unknown"))
        return user_connection == connection
    else:
        # Fallback: identities not included, skip this user to avoid API call
        print_warning(
            f"Connection info not available for user {user['user_id']}, skipping",
            user_id=user["user_id"],
            operation="get_user_id_from_email",
        )
        return False


def get_users_by_email(
    email: str, client: Auth0Client, connection: str | None = None
) -> list[dict[str, Any]]:
    """Fetch full user data from Auth0 using email address.

    This function returns the complete user objects, not just user IDs.
    Use this when you need user details to avoid a second API call.

    Args:
        email: Email address to search for
        client: Auth0 API client
        connection: Optional connection filter (e.g., "google-oauth2", "auth0")

    Returns:
        List[Dict[str, Any]]: List of user objects matching the email and
        connection filter

    Raises:
        UserLookupError: If the lookup failed
    """
    # Fetch users by email
    users = _fetch_users_by_email(email, client)

    # Apply connection filter if specified
    if connection:
        filtered_users = [
            user for user in users if _user_matches_connection(user, connection, email)
        ]
        return filtered_users

    return users


def get_user_email(user_id: str, client: Auth0Client) -> str | None:
    """Fetch user's email address from Auth0.

    Args:
        user_id: The Auth0 user ID
        client: Auth0 API client

    Returns:
        Optional[str]: User's email address, or None if the user does not
        exist or has no email

    Raises:
        UserLookupError: If the lookup failed
    """
    user = get_user_details(user_id, client)
    return user.get("email") if user else None


def get_user_details(user_id: str, client: Auth0Client) -> dict[str, Any] | None:
    """Fetch user details from Auth0 including connection information.

    Args:
        user_id: The Auth0 user ID
        client: Auth0 API client

    Returns:
        Optional[Dict[str, Any]]: User details, or None if the user does not
        exist (HTTP 404)

    Raises:
        UserLookupError: If the lookup failed, or the response has no user in
            it. It is then unknown whether the user exists.
    """
    encoded_id = secure_url_encode(user_id, "user ID")
    result = client.get_user(encoded_id)
    if result.success and result.data and isinstance(result.data, dict):
        return result.data
    if result.status_code == 404:
        return None
    raise UserLookupError(
        f"Could not look up user {user_id}",
        result.error_message or "Auth0 returned no user data",
    )


def revoke_user_sessions(user_id: str, client: Auth0Client) -> bool:
    """Fetch all Auth0 sessions for a user and revoke them one by one.

    Returns:
        bool: True if no sessions were found or every session was revoked,
        False if fetching the sessions or revoking any one failed
    """
    # Get list of sessions for the user
    sessions = _fetch_user_sessions(user_id, client)
    if sessions is None:
        return False

    if not sessions:
        print_info(
            f"No sessions found for user {user_id}",
            user_id=user_id,
            operation="revoke_user_sessions",
        )
        return True

    return _revoke_individual_sessions(sessions, user_id, client)


def _fetch_user_sessions(
    user_id: str, client: Auth0Client
) -> list[dict[str, Any]] | None:
    """Fetch the list of sessions for a user.

    Args:
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        Optional[List[Dict[str, Any]]]: All sessions across every page, or None
        if a request failed or a response has no sessions list
    """
    encoded_id = secure_url_encode(user_id, "user ID")
    sessions: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(_MAX_SESSION_PAGES):
        if cursor:
            result = client.get_user_sessions(encoded_id, from_cursor=cursor)
        else:
            result = client.get_user_sessions(encoded_id)
        if not result.success:
            print_error(
                f"Error fetching sessions for user {user_id}: {result.error_message}",
                user_id=user_id,
                error=result.error_message or "",
                operation="revoke_user_sessions",
            )
            return None
        data = result.data if isinstance(result.data, dict) else {}
        page = data.get("sessions")
        if not isinstance(page, list):
            # Not the same as an empty list: the user may have sessions
            print_error(
                f"Auth0 returned no sessions list for user {user_id}",
                user_id=user_id,
                operation="revoke_user_sessions",
            )
            return None
        sessions.extend(cast(list[dict[str, Any]], page))
        cursor = data.get("next")
        if not cursor:
            return sessions

    print_error(
        f"Stopped listing sessions for user {user_id} after {_MAX_SESSION_PAGES} pages",
        user_id=user_id,
        operation="revoke_user_sessions",
    )
    return None


def _revoke_individual_sessions(
    sessions: list[dict[str, Any]], user_id: str, client: Auth0Client
) -> bool:
    """Revoke individual sessions for a user.

    Args:
        sessions: List of session objects
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        bool: True if every session was revoked
    """
    all_revoked = True
    for session in sessions:
        session_id = session.get("id")
        if not session_id:
            print_warning(
                f"Cannot revoke a session of user {user_id}: Auth0 gave it no ID",
                user_id=user_id,
                operation="revoke_user_sessions",
            )
            all_revoked = False
            continue

        if not _revoke_single_session(session_id, user_id, client):
            all_revoked = False
    return all_revoked


def _revoke_single_session(session_id: str, user_id: str, client: Auth0Client) -> bool:
    """Revoke a single session.

    Args:
        session_id: Session ID to revoke
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        bool: True if the session was revoked
    """
    result = client.delete_session(session_id)
    if result.success:
        print_success(
            f"Revoked session {session_id} for user {user_id}",
            user_id=user_id,
            session_id=session_id,
            operation="revoke_user_sessions",
        )
        return True
    print_warning(
        f"Failed to revoke session {session_id} for user {user_id}: {result.error_message}",
        user_id=user_id,
        session_id=session_id,
        error=result.error_message or "",
        operation="revoke_user_sessions",
    )
    return False


def revoke_user_grants(user_id: str, client: Auth0Client) -> bool:
    """Revoke all application grants (authorized applications) for a user in one call.

    Returns:
        bool: True if grants were revoked successfully, False otherwise
    """
    # Grants endpoint uses user_id as a query parameter, not a path segment,
    # so it must NOT be URL-encoded
    result = client.delete_user_grants(user_id)
    if result.success:
        print_success(
            f"Revoked all application grants for user {user_id}",
            user_id=user_id,
            operation="revoke_user_grants",
        )
        return True
    else:
        print_error(
            f"Error revoking grants for user {user_id}: {result.error_message}",
            user_id=user_id,
            error=result.error_message or "",
            operation="revoke_user_grants",
        )
        return False


def rotate_user_password(user_id: str, client: Auth0Client) -> bool:
    """Rotate user's password to a secure randomly-generated password.

    Args:
        user_id: The Auth0 user ID
        client: Auth0 API client

    Returns:
        bool: True if the password was changed, False otherwise
    """
    return _rotate_password(user_id, client) is PasswordRotation.ROTATED


def _rotate_password(user_id: str, client: Auth0Client) -> PasswordRotation:
    """Set a new random password, and tell a failure from a user without one."""
    from ..utils.password_utils import (
        generate_secure_password,
        get_user_database_connection,
    )

    # Auto-detect user's database connection
    try:
        connection = get_user_database_connection(user_id, client)
    except UserLookupError as e:
        print_error(str(e), user_id=user_id, operation="rotate_user_password")
        return PasswordRotation.FAILED
    if connection is None:
        print_info(
            f"Skipping password rotation for {user_id} (no database connection)",
            user_id=user_id,
            operation="rotate_user_password",
        )
        return PasswordRotation.NO_PASSWORD

    print_info(
        f"Rotating password for user: {user_id}",
        user_id=user_id,
        operation="rotate_user_password",
    )

    # Generate secure random password
    new_password = generate_secure_password(length=16)

    encoded_id = secure_url_encode(user_id, "user ID")
    result = client.update_user(
        encoded_id, {"password": new_password, "connection": connection}
    )
    if result.success:
        print_success(
            f"Successfully rotated password for user {user_id}",
            user_id=user_id,
            operation="rotate_user_password",
        )
        return PasswordRotation.ROTATED
    else:
        print_error(
            f"Error rotating password for user {user_id}: {result.error_message}",
            user_id=user_id,
            error=result.error_message or "",
            operation="rotate_user_password",
        )
        return PasswordRotation.FAILED


def unlink_user_identity(
    user_id: str, provider: str, user_identity_id: str, client: Auth0Client
) -> bool:
    """Unlink a social identity from a user.

    Args:
        user_id: The Auth0 user ID
        provider: The identity provider (e.g., "google-oauth2", "facebook")
        user_identity_id: The identity ID to unlink
        client: Auth0 API client

    Returns:
        bool: True if successful, False otherwise
    """
    encoded_id = secure_url_encode(user_id, "user ID")
    result = client.unlink_identity(encoded_id, provider, user_identity_id)
    if result.success:
        print_success(
            f"Successfully unlinked {provider} identity {user_identity_id} from user {user_id}",
            user_id=user_id,
            provider=provider,
            user_identity_id=user_identity_id,
            operation="unlink_user_identity",
        )
        return True
    else:
        print_error(
            f"Error unlinking {provider} identity {user_identity_id} from user {user_id}: {result.error_message}",
            user_id=user_id,
            provider=provider,
            user_identity_id=user_identity_id,
            error=result.error_message or "",
            operation="unlink_user_identity",
        )
        return False


def batch_user_operations_with_checkpoints(
    user_ids: list[str],
    client: Auth0Client,
    operation: str,
    env: str = "dev",
    resume_checkpoint_id: str | None = None,
    checkpoint_manager: CheckpointManager | None = None,
    options: UserOperationOptions | None = None,
) -> str | None:
    """Perform batch user operations with checkpointing support.

    Args:
        user_ids: List of user IDs/emails to process
        client: Auth0 API client
        operation: Operation to perform ('delete', 'block', 'revoke-grants-only',
            'rotate-password')
        env: Environment (dev/prod)
        resume_checkpoint_id: Optional checkpoint ID to resume from
        checkpoint_manager: Optional checkpoint manager instance
        options: Per-user modifiers (rotate_password, force_otp). Persisted to
            the checkpoint, and the persisted values win when resuming.

    Returns:
        Optional[str]: Checkpoint ID if operation was checkpointed, None if completed
    """
    # Map operation to checkpoint operation type
    operation_type_map = {
        "delete": OperationType.BATCH_DELETE,
        "block": OperationType.BATCH_BLOCK,
        "revoke-grants-only": OperationType.BATCH_REVOKE_GRANTS,
        "rotate-password": OperationType.BATCH_ROTATE_PASSWORD,
    }

    if operation not in operation_type_map:
        raise ValueError(f"Unsupported operation: {operation}")

    operation_type = operation_type_map[operation]
    options = options or _DEFAULT_OPTIONS

    # Use unified checkpoint loading/creation
    config = CheckpointConfig(
        operation_type=operation_type,
        env=env,
        items=user_ids,
        batch_size=50,
        operation_name=operation,
        additional_params={
            "operation": operation,
            "rotate_password": options.rotate_password,
            "force_otp": options.force_otp,
        },
    )

    checkpoint_result = load_or_create_checkpoint(
        resume_checkpoint_id=resume_checkpoint_id,
        checkpoint_manager=checkpoint_manager,
        config=config,
    )

    checkpoint = checkpoint_result.checkpoint
    checkpoint_manager = checkpoint_result.checkpoint_manager

    # Use configuration from checkpoint if resuming
    if checkpoint_result.is_resuming and checkpoint.config:
        env = checkpoint.config.environment
        # Guard against None additional_params
        additional_params = checkpoint.config.additional_params or {}
        operation = additional_params.get("operation", operation)
        # Prefer the persisted modifiers from the checkpoint when resuming, so a
        # resumed run applies the flags the original run was launched with.
        options = UserOperationOptions(
            rotate_password=additional_params.get(
                "rotate_password", options.rotate_password
            ),
            force_otp=additional_params.get("force_otp", options.force_otp),
        )

    try:
        return _process_batch_user_operations_with_checkpoints(
            checkpoint=checkpoint,
            client=client,
            operation=operation,
            checkpoint_manager=checkpoint_manager,
            options=options,
        )
    except KeyboardInterrupt:
        # A second Ctrl-C stops at once, before the current batch is saved.
        # The checkpoint keeps that batch's users in remaining_items, so a
        # resume replays the ones already processed: a delete then fails with
        # 404 and is counted as skipped. Only the first Ctrl-C stops cleanly.
        return _checkpoint_interruption_handler(
            checkpoint, checkpoint_manager, f"{operation.title()} operation"
        )
    except Exception as e:
        return _checkpoint_error_handler(
            checkpoint, checkpoint_manager, f"{operation.title()} operation", e
        )


def _process_batch_user_operations_with_checkpoints(
    checkpoint: Checkpoint,
    client: Auth0Client,
    operation: str,
    checkpoint_manager: CheckpointManager,
    options: UserOperationOptions = _DEFAULT_OPTIONS,
) -> str | None:
    """Process batch user operations with checkpointing support.

    Args:
        checkpoint: Checkpoint to process
        client: Auth0 API client
        operation: Operation to perform
        checkpoint_manager: Checkpoint manager instance
        options: Optional operation modifiers (rotate_password, force_otp)

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    remaining_user_ids = checkpoint.remaining_items.copy()
    batch_size = checkpoint.progress.batch_size

    operation_display = _get_operation_display_name(operation)
    print_info(f"{operation_display} - {len(remaining_user_ids)} remaining users...")

    # Initialize processing state
    tracking_state = _initialize_batch_processing_state()

    # Process remaining user IDs in batches
    with graceful_shutdown():
        interrupted_checkpoint_id = _process_batch_loop(
            remaining_user_ids,
            batch_size,
            checkpoint,
            checkpoint_manager,
            client,
            operation,
            tracking_state,
            options,
        )

    if interrupted_checkpoint_id:
        return interrupted_checkpoint_id

    # Every user is saved by now. A stop here would only cut the summary short
    # and mark a finished run CANCELLED with nothing left to resume.
    with deferred_shutdown():
        _finalize_batch_processing(
            checkpoint, checkpoint_manager, operation, tracking_state, client
        )

    return None  # Operation completed successfully


def _get_operation_display_name(operation: str) -> str:
    """Get display name for operation.

    Args:
        operation: Operation type

    Returns:
        str: Display name for the operation
    """
    return {
        "delete": "Deleting users",
        "block": "Blocking users",
        "revoke-grants-only": "Revoking grants and sessions",
        "rotate-password": "Rotating passwords",
    }.get(operation, "Processing users")


def _initialize_batch_processing_state() -> dict[str, Any]:
    """Initialize state tracking for batch processing.

    Returns:
        dict: Initialized tracking state
    """
    return {"multiple_users": {}, **{key: [] for key in _RESULT_LISTS}}


def _process_batch_loop(
    remaining_user_ids: list[str],
    batch_size: int,
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    client: Auth0Client,
    operation: str,
    tracking_state: dict[str, Any],
    options: UserOperationOptions = _DEFAULT_OPTIONS,
) -> str | None:
    """Process user IDs in batches with checkpoint management.

    Args:
        remaining_user_ids: List of user IDs to process
        batch_size: Size of each batch
        checkpoint: Checkpoint object
        checkpoint_manager: Checkpoint manager instance
        client: Auth0 API client
        operation: Operation to perform
        tracking_state: State tracking dictionary
        options: Optional operation modifiers (rotate_password, force_otp)

    Returns:
        Optional[str]: Checkpoint ID if interrupted, None if completed
    """
    for batch_start in range(0, len(remaining_user_ids), batch_size):
        batch_end = min(batch_start + batch_size, len(remaining_user_ids))
        batch_user_ids = remaining_user_ids[batch_start:batch_end]

        current_batch = checkpoint.progress.current_batch + 1
        total_batches = checkpoint.progress.total_batches

        print_info(
            f"\nProcessing batch {current_batch}/{total_batches} "
            f"({batch_start + 1}-{batch_end} of {len(remaining_user_ids)} remaining)"
        )

        # Process and update batch
        _process_and_update_batch(
            batch_user_ids,
            checkpoint,
            checkpoint_manager,
            client,
            operation,
            tracking_state,
            options,
        )

        # Checked after the batch is saved, so a stop during the last batch
        # is not finalized as COMPLETED with users still remaining. A stop
        # that came after the last user still finalizes: nothing is left to
        # resume, and finalizing writes the failed-users file.
        if shutdown_requested() and checkpoint.remaining_items:
            return _checkpoint_interruption_handler(
                checkpoint, checkpoint_manager, f"{operation.title()} operation"
            )

    return None


def _process_and_update_batch(
    batch_user_ids: list[str],
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    client: Auth0Client,
    operation: str,
    tracking_state: dict[str, Any],
    options: UserOperationOptions = _DEFAULT_OPTIONS,
) -> None:
    """Process a single batch and update checkpoint.

    Args:
        batch_user_ids: User IDs in this batch
        checkpoint: Checkpoint object
        checkpoint_manager: Checkpoint manager instance
        client: Auth0 API client
        operation: Operation to perform
        tracking_state: State tracking dictionary
        options: Optional operation modifiers (rotate_password, force_otp)
    """
    # Process users in this batch
    batch_results = _process_user_batch(batch_user_ids, client, operation, options)

    # Update tracking lists
    tracking_state["multiple_users"].update(batch_results["multiple_users"])
    for key in _RESULT_LISTS:
        tracking_state[key].extend(batch_results[key])

    # Update checkpoint progress
    count_and_list_keys = (
        "processed_count",
        "skipped_count",
        "multiple_users",
        *_RESULT_LISTS,
    )
    results_update = {key: batch_results[key] for key in count_and_list_keys}

    # Only the users actually reached: a shutdown can stop the batch early,
    # and the rest must stay in remaining_items for resume.
    checkpoint_manager.update_checkpoint_progress(
        checkpoint=checkpoint,
        processed_items=batch_results["handled_items"],
        results_update=results_update,
    )

    # Save checkpoint after each batch
    save_checkpoint_or_stop(checkpoint_manager, checkpoint)

    # Raised after the save, so a resume starts from the user that failed
    if batch_results.get("stopped_by"):
        raise batch_results["stopped_by"]


def _finalize_batch_processing(
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    operation: str,
    tracking_state: dict[str, Any],
    client: Auth0Client,
) -> None:
    """Finalize batch processing with summary and completion.

    Args:
        checkpoint: Checkpoint object
        checkpoint_manager: Checkpoint manager instance
        operation: Operation that was performed
        tracking_state: State tracking dictionary (this run only; unused for the
            summary, which reports cumulative totals)
        client: Auth0 API client
    """
    # Read from checkpoint.results, not tracking_state: tracking_state is reset
    # on every invocation, so a resumed run would pair cumulative counts with
    # this-session-only detail lists and under-report the earlier failures.
    results = checkpoint.results
    # Report failures first: they are what the operator must act on, and the
    # summary below makes API calls that could raise and skip this report.
    _report_failed_users(results, operation, checkpoint.checkpoint_id)
    _print_user_operation_summary(
        results.processed_count,
        results.skipped_count,
        results.not_found_users,
        results.invalid_user_ids,
        results.multiple_users,
        client,
        results.force_otp_failed,
        results.force_otp_orphaned,
    )
    _print_id_list(
        "Password not rotated",
        results.users_without_database,
        "these users have no database account, so they have no password",
    )

    # Mark checkpoint as completed
    checkpoint.status = CheckpointStatus.COMPLETED
    checkpoint_manager.save_checkpoint(checkpoint)

    print_success(
        f"{operation.title()} operation completed! Checkpoint: {checkpoint.checkpoint_id}"
    )


def _report_failed_users(
    results: ProcessingResults, operation: str, checkpoint_id: str
) -> None:
    """List users who need another run and write them to a retry file.

    The file is written to the current directory as
    failed_<operation>_<checkpoint_id>.txt, one user ID or email per line.
    Use it as the input file for a new run with the same env and flags.
    Re-running block on a user who is already blocked is safe: it retries the
    session and grant revocation.

    Args:
        results: Cumulative results of the run
        operation: Operation that was performed
        checkpoint_id: Checkpoint ID, used to give the retry file a unique name
    """
    # A user can have several problems, but needs only one retry
    retry_ids = [
        *dict.fromkeys(
            results.failed_users
            + results.revocation_incomplete
            + results.rotation_failed_users
            + results.force_otp_failed  # listed in the operation summary
        )
    ]
    if not retry_ids:
        return

    if results.failed_users:
        _print_user_ids(
            f"\nThe {operation} operation failed for "
            f"{len(results.failed_users)} users:",
            results.failed_users,
        )
    if results.revocation_incomplete:
        _print_user_ids(
            "\nBlocked, but revocation incomplete "
            f"({len(results.revocation_incomplete)}): "
            "these users are blocked, but some sessions or grants were not revoked:",
            results.revocation_incomplete,
        )
    if results.rotation_failed_users:
        _print_user_ids(
            f"\nPassword rotation failed ({len(results.rotation_failed_users)}): "
            "these users still have their old password:",
            results.rotation_failed_users,
        )

    _write_retry_file(retry_ids, operation, checkpoint_id)


def _write_retry_file(user_ids: list[str], operation: str, checkpoint_id: str) -> None:
    """Write user IDs to failed_<operation>_<checkpoint_id>.txt for a re-run."""
    retry_file = f"failed_{operation}_{checkpoint_id}.txt"
    try:
        with safe_file_write(retry_file) as f:
            f.write("\n".join(user_ids) + "\n")
    except FileOperationError as e:
        print_error(
            f"Could not write retry file {retry_file}: {e}. The user IDs "
            f"are still stored in checkpoint {checkpoint_id}."
        )
        return
    print_warning(
        f"Wrote {len(user_ids)} user IDs to "
        f"{os.path.abspath(retry_file)}. To retry, run the same command with "
        "this file as input (same env and flags)."
    )


def _print_user_ids(header: str, user_ids: list[str]) -> None:
    """Print a warning header followed by one user ID per line."""
    print_warning(header)
    for user_id in user_ids:
        print_warning(f"  {user_id}")


def _process_users_in_batch(
    user_ids: list[str],
    client: Auth0Client,
    operation: str,
    results: dict[str, Any],
    options: UserOperationOptions = _DEFAULT_OPTIONS,
) -> dict[str, Any]:
    """Process users in a batch, handling user resolution and operation execution.

    Args:
        user_ids: List of user IDs to process
        client: Auth0 API client
        operation: Operation to perform
        results: Results dictionary to update
        options: Optional operation modifiers (rotate_password, force_otp)

    Returns:
        dict: Updated results dictionary
    """
    with live_progress(len(user_ids), f"Processing {operation}") as advance:
        for user_id in user_ids:
            if shutdown_requested():
                break
            try:
                _process_single_user(user_id, client, operation, results, options)
            except Exception as e:
                # Not a problem with this user alone, such as a refused access
                # token. Stop, and leave this user for the resume.
                results["stopped_by"] = e
                break
            results["handled_items"].append(user_id)
            advance()

    return results


def _process_single_user(
    user_id: str,
    client: Auth0Client,
    operation: str,
    results: dict[str, Any],
    options: UserOperationOptions,
) -> None:
    """Resolve one input line, run the operation on it and record the outcome."""
    user_id = SecurityValidator.sanitize_user_input(user_id)
    if not user_id:
        return

    try:
        resolved_user_id = _resolve_user_identifier_for_batch(user_id, client, results)
    except UserLookupError as e:
        # Unknown whether the user exists, so this is not "not found"
        print_error(str(e), user_id=user_id, operation=operation)
        results["skipped_count"] += 1
        results["failed_users"].append(user_id)
        return
    if resolved_user_id is None:
        results["skipped_count"] += 1
        return

    try:
        success = _execute_user_operation(
            operation, resolved_user_id, client, options, results
        )
    except ValueError as e:
        # An API call refused the ID before changing anything. Record it and
        # keep going, so one bad ID cannot stop the whole run.
        results["invalid_user_ids"].append(f"{resolved_user_id} ({e})")
        results["failed_users"].append(user_id)
        results["skipped_count"] += 1
        return

    has_no_password = (
        operation == "rotate-password"
        and resolved_user_id in results["users_without_database"]
    )
    if has_no_password:
        results["skipped_count"] += 1
    elif success:
        results["processed_count"] += 1
    else:
        results["skipped_count"] += 1
        # Recorded so the user is not lost: it is marked processed in
        # the checkpoint, so resume will not retry it.
        results["failed_users"].append(resolved_user_id)


def _process_user_batch(
    user_ids: list[str],
    client: Auth0Client,
    operation: str,
    options: UserOperationOptions = _DEFAULT_OPTIONS,
) -> dict[str, Any]:
    """Process a batch of users for a specific operation.

    Args:
        user_ids: List of user IDs to process
        client: Auth0 API client
        operation: Operation to perform
        options: Optional operation modifiers (rotate_password, force_otp)

    Returns:
        dict: Processing results for this batch
    """
    results: dict[str, Any] = {
        "processed_count": 0,
        "skipped_count": 0,
        "multiple_users": {},
        "handled_items": [],
        **{key: [] for key in _RESULT_LISTS},
    }

    # Process users using the extracted helper function
    results = _process_users_in_batch(user_ids, client, operation, results, options)

    return results


def _resolve_user_identifier_for_batch(
    user_id: str, client: Auth0Client, results: dict[str, Any]
) -> str | None:
    """Resolve user identifier (email or user ID) to a valid user ID for batch processing.

    Args:
        user_id: User identifier (email or Auth0 user ID)
        client: Auth0 API client
        results: Results dictionary to update

    Returns:
        Optional[str]: Valid user ID if found, None if should skip
    """
    # If input is an email, resolve to user_id
    if looks_like_email(user_id) and user_id.count("@") == 1 and user_id.split("@")[1]:
        resolved_ids = get_user_id_from_email(user_id, client)
        if not resolved_ids:
            results["not_found_users"].append(user_id)
            return None

        if len(resolved_ids) > 1:
            results["multiple_users"][user_id] = resolved_ids
            return None

        # Checked here so an ID the API calls can't take is reported, not fatal
        if not validate_auth0_user_id(resolved_ids[0]):
            results["invalid_user_ids"].append(
                f"{resolved_ids[0]} (resolved from {user_id})"
            )
            # Unlike a typing mistake in the file, this is a real user who was
            # not changed. The email goes to the retry file, as the ID can't work.
            results["failed_users"].append(user_id)
            return None

        return resolved_ids[0]

    # Validate Auth0 user ID format
    elif not validate_auth0_user_id(user_id):
        results["invalid_user_ids"].append(user_id)
        return None

    return user_id


def _block_and_record(
    user_id: str, client: Auth0Client, results: dict[str, Any]
) -> bool:
    """Block a user. Record users who were blocked but not fully revoked.

    Returns:
        bool: True if the block call succeeded
    """
    blocked, revocation_complete = _block_user_steps(user_id, client)
    if blocked and not revocation_complete:
        results.setdefault("revocation_incomplete", []).append(user_id)
    return blocked


def _run_primary_operation(
    operation: str, user_id: str, client: Auth0Client, results: dict[str, Any]
) -> bool:
    """Block, delete or revoke one user.

    Returns:
        bool: True if the operation succeeded, False otherwise
    """
    if operation == "block":
        return _block_and_record(user_id, client, results)
    if operation == "delete":
        return delete_user(user_id, client)
    if operation == "revoke-grants-only":
        sessions_ok = revoke_user_sessions(user_id, client)
        grants_ok = revoke_user_grants(user_id, client)
        return sessions_ok and grants_ok
    return False


def _execute_user_operation(
    operation: str,
    user_id: str,
    client: Auth0Client,
    options: UserOperationOptions = _DEFAULT_OPTIONS,
    results: dict[str, Any] | None = None,
) -> bool:
    """Execute the specified operation on a user.

    Args:
        operation: Operation to perform
        user_id: Auth0 user ID
        client: Auth0 API client
        options: Operation modifiers (rotate_password, force_otp)
        results: Optional results dict for the summary. Gets force_otp outcomes
            ("force_otp_failed", "force_otp_orphaned"), password outcomes
            ("rotation_failed_users", "users_without_database") and partly revoked
            blocks ("revocation_incomplete"), so they are not only logged per user.

    Returns:
        bool: True if the primary operation succeeded, False otherwise
    """
    results = {} if results is None else results
    # Best-effort step-up flag: applied alongside the primary operation but it
    # does not gate that operation's success. Written first so a user cannot
    # re-authenticate without step-up between a revoke and the flag landing;
    # the cost of that ordering is the orphan case recorded below. `delete`
    # never reaches here with force_otp set — the CLI rejects the combination.
    force_otp_ok = True
    force_otp_applied = False
    if options.force_otp and operation != "delete":
        force_otp_ok = set_requires_additional_verification(user_id, client)
        force_otp_applied = force_otp_ok

    # Before the revocation, so an old password can't open a new session
    rotation = None
    if operation == "rotate-password" or (
        options.rotate_password and operation != "delete"
    ):
        rotation = _rotate_password(user_id, client)

    if operation == "rotate-password":
        primary_ok = rotation is not PasswordRotation.FAILED
    else:
        primary_ok = _run_primary_operation(operation, user_id, client, results)

    if rotation is PasswordRotation.NO_PASSWORD:
        results.setdefault("users_without_database", []).append(user_id)
    elif rotation is PasswordRotation.FAILED and primary_ok:
        results.setdefault("rotation_failed_users", []).append(user_id)

    # Both force_otp quadrants that leave the operator with something to act on
    # are recorded. The fourth (primary failed, flag also failed) mutates
    # nothing, so the caller's failed_users entry is the whole story.
    if primary_ok and not force_otp_ok:
        results.setdefault("force_otp_failed", []).append(user_id)
    elif force_otp_applied and not primary_ok:
        results.setdefault("force_otp_orphaned", []).append(user_id)

    return primary_ok


def _display_multiple_users_details(
    multiple_users: dict[str, list[str]], client: Auth0Client
) -> None:
    """List the accounts found for each email that has more than one.

    Args:
        multiple_users: Dict of emails with multiple users
        client: Auth0 API client, used to look up each account's connection
    """
    if not multiple_users:
        return

    user_output(
        f"\nEmails with several accounts, skipped ({len(multiple_users)}). "
        "Use the user ID instead:",
        style="warning",
    )
    for email, user_ids in multiple_users.items():
        user_output(f"  {email}:")
        for uid in user_ids:
            user_output(f"    - {uid} (Connection: {_connection_of(uid, client)})")


def _connection_of(user_id: str, client: Auth0Client) -> str:
    """Name of the user's main connection, or "unknown" if it can't be read."""
    try:
        user = get_user_details(user_id, client)
    except (UserLookupError, AuthenticationError, ValueError):
        # Only decorates the summary. The run itself is already done.
        return "unknown"
    identities = user.get("identities") if user else None
    if not identities:
        return "unknown"
    return str(identities[0].get("connection", "unknown"))


def _print_user_operation_summary(
    processed_count: int,
    skipped_count: int,
    not_found_users: list[str],
    invalid_user_ids: list[str],
    multiple_users: dict[str, list[str]],
    client: Auth0Client,
    force_otp_failed: list[str] | None = None,
    force_otp_orphaned: list[str] | None = None,
) -> None:
    """Print operation summary for user operations.

    Args:
        processed_count: Number of users processed
        skipped_count: Number of users skipped
        not_found_users: List of emails not found
        invalid_user_ids: List of invalid user IDs
        multiple_users: Dict of emails with multiple users
        client: Auth0 API client
        force_otp_failed: User IDs whose requiresAdditionalVerification flag
            could not be set (the primary operation still succeeded)
        force_otp_orphaned: User IDs whose requiresAdditionalVerification flag
            WAS set but whose primary operation then failed, leaving the flag
            on a user that was otherwise not acted on
    """
    user_output("\nOperation Summary:", style="header")
    user_output(f"Total users processed: {processed_count}")
    user_output(f"Total users skipped: {skipped_count}")

    _print_id_list("Not found users", not_found_users)
    _print_id_list("Invalid user IDs", invalid_user_ids)
    _print_id_list(
        "Force-OTP failures",
        force_otp_failed or [],
        "primary operation succeeded but requiresAdditionalVerification "
        "could NOT be set for these users",
    )
    _print_id_list(
        "Force-OTP orphaned",
        force_otp_orphaned or [],
        "requiresAdditionalVerification WAS set but the primary operation "
        "then failed, so these users are flagged but NOT acted on",
    )
    _display_multiple_users_details(multiple_users, client)


def _print_id_list(title: str, ids: list[str], explanation: str = "") -> None:
    """Print a titled list of IDs or emails. Prints nothing for an empty list."""
    if not ids:
        return
    explanation = f" {explanation}:" if explanation else ""
    user_output(f"\n{title} ({len(ids)}):{explanation}", style="warning")
    for item in ids:
        user_output(f"  {item}")
