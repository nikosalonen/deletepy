"""Batch processing operations for Auth0 user management."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.auth0_client import Auth0Client
from ..models.checkpoint import (
    Checkpoint,
    CheckpointStatus,
    OperationType,
)
from ..utils.checkpoint_manager import CheckpointManager
from ..utils.checkpoint_utils import CheckpointConfig, load_or_create_checkpoint
from ..utils.checkpoint_utils import handle_checkpoint_error as _handle_checkpoint_error
from ..utils.checkpoint_utils import (
    handle_checkpoint_interruption as _handle_checkpoint_interruption,
)
from ..utils.display_utils import (
    confirm_in_production,
    count_of,
    live_progress,
    shutdown_requested,
)
from ..utils.output import print_error, print_info, print_success, print_warning
from ..utils.url_utils import secure_url_encode
from ..utils.validators import SecurityValidator
from .user_ops import delete_user, unlink_user_identity


@dataclass
class CheckpointOperationConfig:
    """Configuration for checkpoint-enabled operations."""

    client: Auth0Client
    env: str = "dev"
    resume_checkpoint_id: str | None = None
    checkpoint_manager: CheckpointManager | None = None


@dataclass
class ProcessingConfig:
    """Configuration for process function parameters and additional settings."""

    # Core processing parameters
    dry_run: bool = False
    batch_timeout: int | None = None

    # Operation-specific parameters
    connection_filter: str | None = None
    include_inactive: bool = False
    verify_results: bool = True

    # Additional custom parameters
    custom_params: dict[str, Any] = field(default_factory=dict)

    def get_all_params(self) -> dict[str, Any]:
        """Get all parameters as a dictionary for function calls.

        Returns:
            dict: All configuration parameters combined
        """
        params = {
            "dry_run": self.dry_run,
            "batch_timeout": self.batch_timeout,
            "connection_filter": self.connection_filter,
            "include_inactive": self.include_inactive,
            "verify_results": self.verify_results,
        }

        # Add custom parameters
        params.update(self.custom_params)

        # Remove None values to avoid passing unnecessary parameters
        return {k: v for k, v in params.items() if v is not None}


@dataclass
class ExecuteCheckpointConfig:
    """Configuration for checkpoint execution operations."""

    operation_type: OperationType
    items: list[str]
    config: CheckpointOperationConfig
    process_func: Callable[..., str | None]
    operation_name: str
    auto_delete: bool = True
    processing_config: ProcessingConfig | None = None


def categorize_users(
    found_users: list[dict[str, Any]], auto_delete: bool = True
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Categorize users based on their identity configuration.

    Args:
        found_users: List of users found with the social ID
        auto_delete: Whether to automatically delete users with main identity matches

    Returns:
        Tuple containing:
        - users_to_delete: Users that should be deleted
        - identities_to_unlink: Users where only the identity should be unlinked
        - auth0_main_protected: Multi-identity users whose main identity is a
          database account (protected)
    """
    users_to_delete = []
    identities_to_unlink = []
    auth0_main_protected = []

    for user in found_users:
        category = _determine_user_category(user, auto_delete)
        if category == "delete":
            users_to_delete.append(_create_user_record(user, "Main identity"))
        elif category == "unlink":
            identities_to_unlink.append(_create_user_record(user, "Secondary identity"))
        elif category == "protected":
            reason = (
                "Main identity (protected)"
                if not auto_delete
                else "Database main identity"
            )
            auth0_main_protected.append(_create_user_record(user, reason))

    return users_to_delete, identities_to_unlink, auth0_main_protected


def _determine_user_category(user: dict[str, Any], auto_delete: bool) -> str:
    """Determine the category for a single user based on identity configuration.

    Args:
        user: User data with identities and social_id
        auto_delete: Whether auto-delete is enabled

    Returns:
        str: Category - "delete", "unlink", "protected", or "skip"
    """
    identities = user.get("identities", [])
    social_id = user.get("social_id", "")

    if not identities or not social_id:
        return "skip"

    matching_identity = _find_matching_identity(identities, social_id)
    # Without a provider there is no safe unlink path, so leave the user alone
    if not matching_identity or not matching_identity.get("provider"):
        return "skip"

    if _is_main_identity(identities):
        # Only one identity - this is the main identity
        return "delete" if auto_delete else "protected"

    # Multiple identities - protect users whose main account is a database one
    if _has_database_main_identity(identities):
        return "protected"
    return "unlink"


def _find_matching_identity(
    identities: list[dict[str, Any]], social_id: str
) -> dict[str, Any] | None:
    """Find the identity matching the given social ID.

    Args:
        identities: List of user identities
        social_id: Social media ID to match

    Returns:
        dict | None: Matching identity or None if not found
    """
    for identity in identities:
        if identity.get("user_id") == social_id:
            return identity
    return None


def _is_main_identity(identities: list[dict[str, Any]]) -> bool:
    """Check if this is the user's only/main identity.

    Args:
        identities: List of user identities

    Returns:
        bool: True if this is the main/only identity
    """
    return len(identities) == 1


def _has_database_main_identity(identities: list[dict[str, Any]]) -> bool:
    """Check if the user's main identity is a database (username and password) one.

    Auth0 lists the main identity first. Database identities have provider
    "auth0" whatever the connection is named (e.g.
    "Username-Password-Authentication"), so match on the provider.

    Args:
        identities: List of user identities

    Returns:
        bool: True if the first identity is a non-social "auth0" identity
    """
    if not identities:
        return False
    main_identity = identities[0]
    return (
        main_identity.get("provider") == "auth0"
        and main_identity.get("isSocial", False) is False
    )


def _create_user_record(user: dict[str, Any], reason: str) -> dict[str, str]:
    """Create a standardized user record for categorization results.

    Args:
        user: User data
        reason: Reason for categorization

    Returns:
        dict: Standardized user record
    """
    identities = user.get("identities", [])
    social_id = user.get("social_id", "")
    matching_identity = _find_matching_identity(identities, social_id)
    # The unlink endpoint and the detached user ID both use the provider
    # (e.g. "google-oauth2"), which differs from a renamed connection's name.
    matching_provider = (
        matching_identity.get("provider", "") if matching_identity else ""
    )

    return {
        "user_id": user.get("user_id", ""),
        "email": user.get("email", ""),
        "matching_provider": matching_provider,
        "social_id": social_id,
        "reason": reason,
    }


def _display_search_results(
    total_ids: int,
    found_users: list[dict[str, Any]],
    not_found_ids: list[str],
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
    auth0_main_protected: list[dict[str, Any]],
    auto_delete: bool = True,
) -> None:
    """Display search results summary.

    Args:
        total_ids: Total number of social IDs searched
        found_users: All users found with any of the social IDs
        not_found_ids: Social IDs that were not found
        users_to_delete: Users that will be deleted
        identities_to_unlink: Users where identities will be unlinked
        auth0_main_protected: Users that are protected from deletion
        auto_delete: Whether auto-delete is enabled
    """
    _print_search_summary(total_ids, found_users, not_found_ids)
    _print_not_found_ids(not_found_ids)
    _print_category_counts(users_to_delete, identities_to_unlink, auth0_main_protected)
    _print_category_details(users_to_delete, identities_to_unlink, auth0_main_protected)


def _print_search_summary(
    total_ids: int, found_users: list[dict[str, Any]], not_found_ids: list[str]
) -> None:
    """Print basic search results summary.

    Args:
        total_ids: Total number of social IDs searched
        found_users: All users found with any of the social IDs
        not_found_ids: Social IDs that were not found
    """
    print_info("\nSearch Results Summary:", operation="social_search_summary")
    print_info(f"Total social IDs searched: {total_ids}", total_ids=total_ids)
    print_info(f"Users found: {len(found_users)}", users_found=len(found_users))
    print_info(
        f"Social IDs not found: {len(not_found_ids)}",
        not_found_count=len(not_found_ids),
    )


def _print_not_found_ids(not_found_ids: list[str]) -> None:
    """Print list of social IDs that were not found.

    Args:
        not_found_ids: Social IDs that were not found
    """
    if not_found_ids:
        print_warning("\nSocial IDs not found:", count=len(not_found_ids))
        for social_id in not_found_ids:
            print_info(f"  {social_id}", social_id=social_id, status="not_found")


def _print_category_counts(
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
    auth0_main_protected: list[dict[str, Any]],
) -> None:
    """Print user category counts.

    Args:
        users_to_delete: Users that will be deleted
        identities_to_unlink: Users where identities will be unlinked
        auth0_main_protected: Users that are protected from deletion
    """
    print_info("\nUser Categories:", operation="categorization")
    print_info(
        f"  Users to delete: {len(users_to_delete)}", delete_count=len(users_to_delete)
    )
    print_info(
        f"  Identities to unlink: {len(identities_to_unlink)}",
        unlink_count=len(identities_to_unlink),
    )
    print_info(
        f"  Protected users: {len(auth0_main_protected)}",
        protected_count=len(auth0_main_protected),
    )


def _print_category_details(
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
    auth0_main_protected: list[dict[str, Any]],
) -> None:
    """Print detailed user lists for each category.

    Args:
        users_to_delete: Users that will be deleted
        identities_to_unlink: Users where identities will be unlinked
        auth0_main_protected: Users that are protected from deletion
    """
    if users_to_delete:
        _print_user_list("\nUsers that will be deleted:", users_to_delete, "delete")

    if identities_to_unlink:
        _print_user_list(
            "\nUsers where identities will be unlinked:", identities_to_unlink, "unlink"
        )

    if auth0_main_protected:
        _print_user_list(
            "\nProtected users (database main identity) are skipped. "
            "Their social identity stays linked:",
            auth0_main_protected,
            "protected",
            warn=True,
        )


def _print_user_list(
    header: str, user_list: list[dict[str, Any]], action: str, warn: bool = False
) -> None:
    """Print a formatted list of users.

    Args:
        header: Header text for the list
        user_list: List of user records to print
        action: Action type for logging context
        warn: Print the header as a warning instead of info
    """
    show_header = print_warning if warn else print_info
    show_header(header, count=len(user_list))
    for user in user_list:
        print_info(
            f"  {user['user_id']} ({user['email']}) - {user['reason']}",
            user_id=user["user_id"],
            email=user["email"],
            reason=user["reason"],
            action=action,
        )


def _handle_auto_delete_operations(
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
    client: Auth0Client,
    env: str = "dev",
    auto_delete: bool = True,
) -> None:
    """Handle automatic deletion and unlinking operations.

    Args:
        users_to_delete: Users that should be deleted
        identities_to_unlink: Users where identities should be unlinked
        client: Auth0 API client
        env: Environment (dev/prod) for confirmation prompts
        auto_delete: Whether to perform automatic operations
    """
    total_operations = len(users_to_delete) + len(identities_to_unlink)

    if total_operations == 0:
        # Not a success message: protected users may still have the social
        # identity linked.
        print_info("\nNo users to delete or unlink.", operation="auto_delete")
        return

    if auto_delete:
        if env != "dev" and not _confirm_unlink_in_production(
            client, len(users_to_delete), len(identities_to_unlink)
        ):
            return

        deletion_results = _handle_user_deletions(users_to_delete, client)
        unlinking_results = _handle_identity_unlinking(identities_to_unlink, client)

        _print_operations_summary(
            deletion_results, unlinking_results, users_to_delete, identities_to_unlink
        )

    elif total_operations > 0 and not auto_delete:
        _print_disabled_operations_notice(
            total_operations, users_to_delete, identities_to_unlink
        )


def _confirm_unlink_in_production(
    client: Auth0Client, delete_count: int, unlink_count: int
) -> bool:
    """Show the exact deletions and unlinks, then ask for the typed word.

    Called after the lookups, so the counts are what will really happen.

    Args:
        client: Auth0 API client, used to name the tenant
        delete_count: Users that will be deleted
        unlink_count: Users whose social identity will be unlinked

    Returns:
        bool: True if the user confirmed
    """
    details = []
    if delete_count:
        details.append(
            f"Delete {count_of(delete_count, 'user')} whose only identity is the "
            "social one. This cannot be undone."
        )
    if unlink_count:
        details.append(
            f"Unlink the social identity from {count_of(unlink_count, 'user')}. "
            "Their accounts stay. If an unlinked identity is left as its own "
            "account, that account is deleted."
        )
    return confirm_in_production(
        "Unlink social identities",
        details,
        tenant=client.context.domain,
        confirm_word="unlink",
    )


def _handle_user_deletions(
    users_to_delete: list[dict[str, Any]], client: Auth0Client
) -> dict[str, int]:
    """Handle deletion of users marked for deletion.

    Args:
        users_to_delete: List of users to delete
        client: Auth0 API client

    Returns:
        dict: Results with deleted_count and failed_deletions
    """
    deleted_count = 0
    failed_deletions = 0

    if not users_to_delete:
        return {"deleted_count": 0, "failed_deletions": 0}

    print_info(
        f"\nDeleting {len(users_to_delete)} users...",
        count=len(users_to_delete),
        operation="delete_users",
    )

    with live_progress(len(users_to_delete), "Deleting users") as advance:
        for user in users_to_delete:
            if shutdown_requested():
                break

            if _delete_user_or_report(user["user_id"], client):
                deleted_count += 1
            else:
                failed_deletions += 1

            advance()
    return {"deleted_count": deleted_count, "failed_deletions": failed_deletions}


def _delete_user_or_report(user_id: str, client: Auth0Client) -> bool:
    """Delete a user, turning a rejected user ID into a reported failure."""
    try:
        return delete_user(user_id, client)
    except ValueError as e:
        print_error(
            f"Cannot delete user {user_id}: {e}",
            user_id=user_id,
            operation="delete_users",
        )
        return False


def _handle_identity_unlinking(
    identities_to_unlink: list[dict[str, Any]], client: Auth0Client
) -> dict[str, int]:
    """Handle unlinking of identities and cleanup of orphaned users.

    Detached users created by Auth0 when a secondary identity is unlinked are
    cleaned up in a deferred sweep AFTER the unlink loop completes, using
    strongly-consistent GET-by-id rather than the eventually-consistent search
    endpoint. This avoids missing detached accounts when Auth0's search index
    has not yet caught up.

    Args:
        identities_to_unlink: List of identities to unlink
        client: Auth0 API client

    Returns:
        dict: Results with counts for various operations
    """
    results = {
        "unlinked_count": 0,
        "failed_unlinks": 0,
        "orphaned_users_deleted": 0,
        "orphaned_users_failed": 0,
        "orphaned_users_lookup_failed": 0,
    }

    if not identities_to_unlink:
        return results

    print_warning(
        f"\nUnlinking {len(identities_to_unlink)} identities...",
        count=len(identities_to_unlink),
        operation="unlink_identities",
    )

    detached_targets: list[tuple[str, str]] = []

    with live_progress(len(identities_to_unlink), "Unlinking identities") as advance:
        for user in identities_to_unlink:
            if shutdown_requested():
                break

            _process_single_identity_unlink(user, client, results, detached_targets)
            advance()

    if detached_targets:
        _sweep_detached_social_users(detached_targets, client, results)

    return results


def _process_single_identity_unlink(
    user: dict[str, Any],
    client: Auth0Client,
    results: dict[str, int],
    detached_targets: list[tuple[str, str]],
) -> None:
    """Process unlinking of a single identity.

    Performs the unlink and the strongly-consistent "user has no remaining
    identities" check inline. Defers detached-user cleanup to the post-loop
    sweep by appending to ``detached_targets``.

    Args:
        user: User data with identity information
        client: Auth0 API client
        results: Results dictionary to update
        detached_targets: Output list for (provider, social_id) pairs whose
            unlink succeeded, to be cleaned up in the deferred sweep
    """
    provider = user["matching_provider"]
    social_id = user["social_id"]
    try:
        success = unlink_user_identity(user["user_id"], provider, social_id, client)
        if success:
            results["unlinked_count"] += 1
            _delete_orphaned_user_if_empty(user["user_id"], client, results)
            # Guard: only enqueue the sweep target when the constructed
            # detached user_id differs from the primary. If they match (the
            # primary itself was a social account), the sweep would otherwise
            # be able to delete the still-active primary on a transient
            # orphan-check failure.
            if f"{provider}|{social_id}" != user["user_id"]:
                detached_targets.append((provider, social_id))
        else:
            results["failed_unlinks"] += 1
    except Exception as e:
        print_error(
            f"\nFailed to unlink identity {user['social_id']} from user {user['user_id']}: {e}",
            user_id=user["user_id"],
            social_id=user["social_id"],
            operation="unlink_identity",
        )
        results["failed_unlinks"] += 1


def _delete_orphaned_user_if_empty(
    user_id: str, client: Auth0Client, results: dict[str, int]
) -> None:
    """Delete the original user if no identities remain after unlinking.

    Uses GET-by-id which is strongly consistent, so this is safe to run
    immediately after the unlink call.

    Args:
        user_id: Auth0 user ID to inspect
        client: Auth0 API client
        results: Results dictionary to update
    """
    remaining_identities = _get_user_identity_count(user_id, client)
    if remaining_identities is None:
        # Lookup itself failed — we cannot tell whether the user is now
        # orphaned. Surface this distinctly from a delete failure so the
        # operator knows cleanup is incomplete and may need a re-run.
        results["orphaned_users_lookup_failed"] += 1
        return
    if remaining_identities == 0:
        _delete_orphaned_user(user_id, client, results)


def _delete_orphaned_user(
    user_id: str, client: Auth0Client, results: dict[str, int]
) -> None:
    """Delete a user that has no remaining identities.

    Args:
        user_id: User ID to delete
        client: Auth0 API client
        results: Results dictionary to update
    """
    print_warning(
        f"User {user_id} has no remaining identities after unlinking, deleting...",
        user_id=user_id,
        operation="delete_orphaned_user",
    )
    if delete_user(user_id, client):
        results["orphaned_users_deleted"] += 1
    else:
        results["orphaned_users_failed"] += 1


def _sweep_detached_social_users(
    detached_targets: list[tuple[str, str]],
    client: Auth0Client,
    results: dict[str, int],
) -> None:
    """Delete detached user accounts produced by identity unlinking.

    When Auth0 unlinks a secondary identity, it creates a standalone user
    whose ``user_id`` is ``"{provider}|{social_id}"``. We look it up directly
    via GET-by-id (strongly consistent). The Auth0 search endpoint is
    eventually consistent and can miss accounts that have not yet been
    indexed, so it is unsuitable here.

    A 404 is treated as a no-op: the account either was already cleaned up or
    never split out.

    Args:
        detached_targets: List of (provider, social_id) pairs collected
            during the unlink loop
        client: Auth0 API client
        results: Results dictionary to update
    """
    print_info(
        f"\nChecking for {len(detached_targets)} detached user accounts to clean up...",
        count=len(detached_targets),
        operation="sweep_detached_users",
    )

    processed = 0
    with live_progress(len(detached_targets), "Cleaning up detached users") as advance:
        for provider, social_id in detached_targets:
            if shutdown_requested():
                break
            _lookup_and_delete_detached_user(provider, social_id, client, results)
            processed += 1
            advance()

    unprocessed = len(detached_targets) - processed
    if unprocessed > 0:
        print_warning(
            f"\nShutdown requested mid-sweep: {unprocessed} detached user "
            "candidates were not checked. Re-run to complete cleanup.",
            unprocessed=unprocessed,
            operation="sweep_detached_users",
        )


def _lookup_and_delete_detached_user(
    provider: str,
    social_id: str,
    client: Auth0Client,
    results: dict[str, int],
) -> None:
    """Look up a detached user by constructed user_id and delete if present.

    Args:
        provider: Identity provider from the original identity (e.g. "google-oauth2")
        social_id: Social media ID
        client: Auth0 API client
        results: Results dictionary to update
    """
    user_id = f"{provider}|{social_id}"
    try:
        encoded_id = secure_url_encode(user_id, "user ID")
    except ValueError as e:
        # Its state is unknown, so count it with the other lookup failures
        print_error(
            f"Cannot look up detached user {user_id}: {e}",
            user_id=user_id,
            operation="lookup_detached_user",
        )
        results["orphaned_users_lookup_failed"] += 1
        return
    result = client.get_user(encoded_id)

    if result.success:
        if delete_user(user_id, client):
            results["orphaned_users_deleted"] += 1
        else:
            results["orphaned_users_failed"] += 1
        return

    if result.status_code == 404:
        return

    # Non-404 lookup failure: bucketed separately from delete failures because
    # the user's actual state is unknown (token expiry, exhausted 429 retries,
    # 5xx, transport errors). Auth0Client retries 429/idempotent-5xx
    # internally; reaching here means those retries were exhausted.
    error_detail = result.error_message or f"HTTP {result.status_code}"
    print_error(
        f"Error looking up detached user {user_id}: {error_detail}",
        user_id=user_id,
        social_id=social_id,
        operation="lookup_detached_user",
    )
    results["orphaned_users_lookup_failed"] += 1


def _print_operations_summary(
    deletion_results: dict[str, int],
    unlinking_results: dict[str, int],
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
) -> None:
    """Print summary of completed operations.

    Args:
        deletion_results: Results from user deletions
        unlinking_results: Results from identity unlinking
        users_to_delete: Original list of users to delete
        identities_to_unlink: Original list of identities to unlink
    """
    print_success("\nOperations Summary:", operation="operations_summary")

    if users_to_delete:
        print_info(
            f"Users deleted: {deletion_results['deleted_count']}",
            deleted_count=deletion_results["deleted_count"],
        )
        print_info(
            f"Failed deletions: {deletion_results['failed_deletions']}",
            failed_deletions=deletion_results["failed_deletions"],
        )

    if identities_to_unlink:
        print_info(
            f"Identities unlinked: {unlinking_results['unlinked_count']}",
            unlinked_count=unlinking_results["unlinked_count"],
        )
        print_info(
            f"Failed unlinks: {unlinking_results['failed_unlinks']}",
            failed_unlinks=unlinking_results["failed_unlinks"],
        )

        if unlinking_results["orphaned_users_deleted"] > 0:
            print_info(
                f"Orphaned users deleted: {unlinking_results['orphaned_users_deleted']}",
                orphaned_users_deleted=unlinking_results["orphaned_users_deleted"],
            )

        if unlinking_results["orphaned_users_failed"] > 0:
            print_info(
                f"Failed orphaned user deletions: {unlinking_results['orphaned_users_failed']}",
                orphaned_users_failed=unlinking_results["orphaned_users_failed"],
            )

        if unlinking_results.get("orphaned_users_lookup_failed", 0) > 0:
            print_warning(
                "Orphaned user lookups failed (state unknown, re-run recommended): "
                f"{unlinking_results['orphaned_users_lookup_failed']}",
                orphaned_users_lookup_failed=unlinking_results[
                    "orphaned_users_lookup_failed"
                ],
            )


def _print_disabled_operations_notice(
    total_operations: int,
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
) -> None:
    """Print notice when auto_delete is disabled but operations were found.

    Args:
        total_operations: Total number of operations found
        users_to_delete: Users that would be deleted
        identities_to_unlink: Identities that would be unlinked
    """
    print_warning(
        f"\nNote: {total_operations} operations found, but auto_delete is disabled.",
        total_operations=total_operations,
        auto_delete=False,
    )
    print_info(
        f"- {len(users_to_delete)} users would be deleted",
        delete_count=len(users_to_delete),
    )
    print_info(
        f"- {len(identities_to_unlink)} identities would be unlinked",
        unlink_count=len(identities_to_unlink),
    )


def _get_user_identity_count(user_id: str, client: Auth0Client) -> int | None:
    """Get the number of identities for a user.

    Args:
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        int: Number of identities for the user, or None on API failure
    """
    encoded_id = secure_url_encode(user_id, "user ID")
    result = client.get_user(encoded_id)

    if not result.success:
        print_error(
            f"Error getting user identity count for {user_id}: {result.error_message}",
            user_id=user_id,
            error=result.error_message or "",
            operation="get_user_identity_count",
        )
        return None

    user_data = result.data if isinstance(result.data, dict) else {}
    identities = user_data.get("identities", [])
    return len(identities) if isinstance(identities, list) else 0


def _execute_batch_processing_loop(
    remaining_items: list[str],
    batch_size: int,
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    batch_processor_func: Callable[..., dict[str, int]],
    operation_name: str,
    *processor_args: Any,
) -> str | None:
    """Execute batch processing loop with checkpoint support.

    Args:
        remaining_items: Items to process in batches
        batch_size: Size of each batch
        checkpoint: Checkpoint to update
        checkpoint_manager: Checkpoint manager instance
        batch_processor_func: Function to process each batch
        operation_name: Name of the operation for logging
        *processor_args: Additional arguments for the batch processor

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    # Process items in batches
    for batch_start in range(0, len(remaining_items), batch_size):
        if shutdown_requested():
            print_warning(f"\n{operation_name} interrupted")
            checkpoint_manager.save_checkpoint(checkpoint)
            return checkpoint.checkpoint_id

        batch_end = min(batch_start + batch_size, len(remaining_items))
        batch_items = remaining_items[batch_start:batch_end]

        current_batch = checkpoint.progress.current_batch + 1
        total_batches = checkpoint.progress.total_batches

        print_info(
            f"\nProcessing batch {current_batch}/{total_batches} "
            f"({batch_start + 1}-{batch_end} of {len(remaining_items)} remaining)"
        )

        # Process batch using the provided function
        batch_results = batch_processor_func(batch_items, *processor_args)

        # Update checkpoint progress
        results_update = {"processed_count": len(batch_items), **batch_results}

        checkpoint_manager.update_checkpoint_progress(
            checkpoint=checkpoint,
            processed_items=batch_items,
            results_update=results_update,
        )

        # Save checkpoint after each batch
        checkpoint_manager.save_checkpoint(checkpoint)

    return None  # Completed successfully


def _process_batch_items_with_checkpoints(
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    batch_processor_func: Callable[..., dict[str, int]],
    operation_name: str,
    *processor_args: Any,
) -> str | None:
    """Process items in batches with checkpoint support.

    Args:
        checkpoint: Checkpoint to process
        checkpoint_manager: Checkpoint manager instance
        batch_processor_func: Function to process each batch
        operation_name: Name of the operation for logging
        *processor_args: Additional arguments for the batch processor

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    remaining_items = checkpoint.remaining_items.copy()
    batch_size = checkpoint.progress.batch_size

    if not remaining_items:
        print_info(f"No remaining items to process for {operation_name}")
        _finalize_checkpoint_completion(checkpoint, checkpoint_manager, operation_name)
        return None

    print_info(
        f"Processing {len(remaining_items)} remaining items for {operation_name}..."
    )

    # Execute the batch processing loop
    result = _execute_batch_processing_loop(
        remaining_items,
        batch_size,
        checkpoint,
        checkpoint_manager,
        batch_processor_func,
        operation_name,
        *processor_args,
    )

    # If operation was interrupted, return checkpoint ID
    if result is not None:
        return result

    # Mark checkpoint as completed
    _finalize_checkpoint_completion(checkpoint, checkpoint_manager, operation_name)
    return None


def _finalize_checkpoint_completion(
    checkpoint: Checkpoint, checkpoint_manager: CheckpointManager, operation_name: str
) -> None:
    """Finalize checkpoint completion.

    Args:
        checkpoint: Checkpoint to finalize
        checkpoint_manager: Checkpoint manager instance
        operation_name: Name of the operation for logging
    """
    checkpoint.status = CheckpointStatus.COMPLETED
    checkpoint_manager.save_checkpoint(checkpoint)
    print_success(f"{operation_name} completed! Checkpoint: {checkpoint.checkpoint_id}")


def _setup_checkpoint_operation_from_config(
    exec_config: ExecuteCheckpointConfig,
) -> tuple[Checkpoint, CheckpointManager, str, bool]:
    """Set up checkpoint operation from execution config.

    Args:
        exec_config: Configuration for checkpoint execution

    Returns:
        Tuple of (checkpoint, checkpoint_manager, env, auto_delete)
    """
    if exec_config.processing_config is None:
        exec_config.processing_config = ProcessingConfig()

    config = CheckpointConfig(
        operation_type=exec_config.operation_type,
        items=exec_config.items,
        env=exec_config.config.env,
        auto_delete=exec_config.auto_delete,
        operation_name=exec_config.operation_name,
    )

    result = load_or_create_checkpoint(
        resume_checkpoint_id=exec_config.config.resume_checkpoint_id,
        checkpoint_manager=exec_config.config.checkpoint_manager,
        config=config,
    )

    return result.checkpoint, result.checkpoint_manager, result.env, result.auto_delete


def _prepare_process_parameters(
    exec_config: ExecuteCheckpointConfig,
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    env: str,
    auto_delete: bool,
) -> dict[str, Any]:
    """Prepare process function parameters dictionary.

    Args:
        exec_config: Configuration for checkpoint execution
        checkpoint: Checkpoint instance
        checkpoint_manager: Checkpoint manager instance
        env: Environment name
        auto_delete: Whether auto-delete is enabled

    Returns:
        Dictionary of process function parameters
    """
    process_params = {
        "checkpoint": checkpoint,
        "client": exec_config.config.client,
        "env": env,
        "auto_delete": auto_delete,
        "checkpoint_manager": checkpoint_manager,
    }

    # Add processing configuration parameters
    if exec_config.processing_config is not None:
        process_params.update(exec_config.processing_config.get_all_params())

    return process_params


def _execute_process_function_with_error_handling(
    exec_config: ExecuteCheckpointConfig,
    process_params: dict[str, Any],
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
) -> str | None:
    """Execute process function with error handling.

    Args:
        exec_config: Configuration for checkpoint execution
        process_params: Parameters for the process function
        checkpoint: Checkpoint instance
        checkpoint_manager: Checkpoint manager instance

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    try:
        return exec_config.process_func(**process_params)
    except KeyboardInterrupt:
        return _handle_checkpoint_interruption(
            checkpoint,
            checkpoint_manager,
            f"{exec_config.operation_name.replace('_', ' ').title()} operation",
        )
    except Exception as e:
        return _handle_checkpoint_error(
            checkpoint,
            checkpoint_manager,
            f"{exec_config.operation_name.replace('_', ' ').title()} operation",
            e,
        )


def _execute_with_checkpoints(
    operation_type: OperationType,
    items: list[str],
    config: CheckpointOperationConfig,
    process_func: Callable[..., str | None],
    operation_name: str,
    auto_delete: bool = True,
    processing_config: ProcessingConfig | None = None,
) -> str | None:
    """Execute operation with checkpoint lifecycle management.

    Args:
        operation_type: Type of operation to checkpoint
        items: List of items to process
        config: Configuration for checkpoint operations
        process_func: Function to process the operation
        operation_name: Name of the operation for logging
        auto_delete: Whether auto-delete is enabled
        processing_config: Additional processing configuration parameters

    Returns:
        Optional[str]: Checkpoint ID if operation was checkpointed, None if completed
    """
    exec_config = ExecuteCheckpointConfig(
        operation_type=operation_type,
        items=items,
        config=config,
        process_func=process_func,
        operation_name=operation_name,
        auto_delete=auto_delete,
        processing_config=processing_config,
    )

    (
        checkpoint,
        checkpoint_manager,
        env,
        auto_delete,
    ) = _setup_checkpoint_operation_from_config(exec_config)

    process_params = _prepare_process_parameters(
        exec_config, checkpoint, checkpoint_manager, env, auto_delete
    )

    return _execute_process_function_with_error_handling(
        exec_config, process_params, checkpoint, checkpoint_manager
    )


def find_users_by_social_media_ids_with_checkpoints(
    social_ids: list[str],
    config: CheckpointOperationConfig,
    auto_delete: bool = True,
) -> str | None:
    """Find Auth0 users with social media IDs and optionally delete them with checkpointing.

    Args:
        social_ids: List of social media IDs to search for
        config: Configuration for checkpoint operations (token, base_url, env, etc.)
        auto_delete: Whether to automatically delete users with main identity matches

    Returns:
        Optional[str]: Checkpoint ID if operation was checkpointed, None if completed
    """
    return _execute_with_checkpoints(
        operation_type=OperationType.SOCIAL_UNLINK,
        items=social_ids,
        config=config,
        process_func=_process_social_search_with_checkpoints,
        operation_name="social_unlink",
        auto_delete=auto_delete,
        processing_config=ProcessingConfig(),
    )


def _process_social_search_batch(
    batch_social_ids: list[str],
    client: Auth0Client,
    accumulator: dict[str, list[Any]],
) -> dict[str, int]:
    """Process a batch of social IDs and update accumulator.

    Args:
        batch_social_ids: Batch of social IDs to process
        client: Auth0 API client
        accumulator: Results accumulator to update

    Returns:
        Dict[str, int]: Batch processing results
    """
    found_users, not_found_ids = search_batch_social_ids(batch_social_ids, client)
    accumulator["found_users"].extend(found_users)
    accumulator["not_found_ids"].extend(not_found_ids)
    return {"processed_count": len(batch_social_ids)}


def _handle_social_search_completion(
    results_accumulator: dict[str, list[Any]],
    checkpoint: Checkpoint,
    client: Auth0Client,
    env: str,
    auto_delete: bool,
) -> None:
    """Handle completion of social search with results processing.

    Args:
        results_accumulator: Accumulated search results
        checkpoint: Checkpoint being processed
        client: Auth0 API client
        env: Environment name
        auto_delete: Whether auto-delete is enabled
    """
    found_users = results_accumulator["found_users"]
    not_found_ids = results_accumulator["not_found_ids"]

    _process_final_social_search_results(
        found_users, not_found_ids, checkpoint, client, auto_delete
    )


def _process_social_search_with_checkpoints(
    checkpoint: Checkpoint,
    client: Auth0Client,
    env: str,
    auto_delete: bool,
    checkpoint_manager: CheckpointManager,
    **_kwargs: Any,
) -> str | None:
    """Process social search operation with checkpointing support.

    Called via _execute_with_checkpoints which unpacks ProcessingConfig params
    as keyword arguments. Unused params are absorbed by **_kwargs.

    Args:
        checkpoint: Checkpoint to process
        client: Auth0 API client
        env: Environment
        auto_delete: Whether to auto-delete users
        checkpoint_manager: Checkpoint manager instance
        **_kwargs: Additional params from ProcessingConfig (unused by this operation)

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    # Initialize accumulator for results
    results_accumulator: dict[str, list[Any]] = {"found_users": [], "not_found_ids": []}

    # Process batches using common batch processing logic
    result = _process_batch_items_with_checkpoints(
        checkpoint,
        checkpoint_manager,
        _process_social_search_batch,
        "Social search",
        client,
        results_accumulator,
    )

    # If operation was interrupted, return checkpoint ID
    if result is not None:
        return result

    # Handle completion by processing final results
    _handle_social_search_completion(
        results_accumulator, checkpoint, client, env, auto_delete
    )

    return None  # Operation completed successfully


def _process_final_social_search_results(
    found_users: list[dict[str, Any]],
    not_found_ids: list[str],
    checkpoint: Checkpoint,
    client: Auth0Client,
    auto_delete: bool,
) -> None:
    """Process final social search results and perform operations.

    Args:
        found_users: All users found during search
        not_found_ids: Social IDs that were not found
        checkpoint: Current checkpoint
        client: Auth0 API client
        auto_delete: Whether to auto-delete users
    """
    total_processed = len(checkpoint.processed_items) + len(checkpoint.remaining_items)

    # Categorize users based on their identity configuration
    users_to_delete, identities_to_unlink, auth0_main_protected = categorize_users(
        found_users, auto_delete
    )

    # Display search results
    _display_search_results(
        total_processed,
        found_users,
        not_found_ids,
        users_to_delete,
        identities_to_unlink,
        auth0_main_protected,
        auto_delete,
    )

    # Handle auto-delete operations
    _handle_auto_delete_operations(
        users_to_delete,
        identities_to_unlink,
        client,
        client.context.env,
        auto_delete,
    )


def search_batch_social_ids(
    social_ids: list[str], client: Auth0Client
) -> tuple[list[dict[str, Any]], list[str]]:
    """Search for users with a batch of social media IDs.

    Args:
        social_ids: List of social media IDs to search for
        client: Auth0 API client

    Returns:
        Tuple of (found_users, not_found_ids)
    """
    found_users = []
    not_found_ids = []

    with live_progress(len(social_ids), "Searching social IDs") as advance:
        for social_id in social_ids:
            if shutdown_requested():
                break

            social_id = SecurityValidator.sanitize_user_input(social_id)
            if not social_id:
                advance()
                continue

            # Search for users with this social ID
            users_found = _search_single_social_id(social_id, client)
            if users_found:
                # Add social_id to each user for later processing
                for user in users_found:
                    user["social_id"] = social_id
                found_users.extend(users_found)
            else:
                not_found_ids.append(social_id)

            advance()
    return found_users, not_found_ids


def _search_single_social_id(
    social_id: str, client: Auth0Client
) -> list[dict[str, Any]]:
    """Search for users with a specific social media ID.

    Args:
        social_id: The social media ID to search for
        client: Auth0 API client

    Returns:
        List[Dict[str, Any]]: List of users found with this social ID
    """
    query = f'identities.user_id:"{social_id}"'
    result = client.search_users(query)

    found_users: list[dict[str, Any]] = []

    if not result.success:
        print_error(
            f"Error searching for social ID {social_id}: {result.error_message}",
            social_id=social_id,
            operation="social_search",
        )
        return found_users

    data = result.data if isinstance(result.data, dict) else {}
    if "users" in data:
        for user in data["users"]:
            # Verify this user actually has the social ID
            if "identities" in user and isinstance(user["identities"], list):
                for identity in user["identities"]:
                    if identity.get("user_id") == social_id:
                        found_users.append(user)
                        break

    return found_users


def check_unblocked_users_with_checkpoints(
    user_ids: list[str],
    config: CheckpointOperationConfig,
) -> str | None:
    """Check unblocked users with checkpointing support.

    Args:
        user_ids: List of Auth0 user IDs to check
        config: Configuration for checkpoint operations (token, base_url, env, etc.)

    Returns:
        Optional[str]: Checkpoint ID if operation was checkpointed, None if completed
    """
    return _execute_with_checkpoints(
        operation_type=OperationType.CHECK_UNBLOCKED,
        items=user_ids,
        config=config,
        process_func=_process_check_unblocked_with_checkpoints,
        operation_name="check_unblocked",
        auto_delete=False,  # Not relevant for check operations
        processing_config=ProcessingConfig(),
    )


def _process_check_unblocked_batch(
    batch_user_ids: list[str],
    client: Auth0Client,
    accumulator: dict[str, list[str]],
) -> dict[str, int]:
    """Process a batch of user IDs to check for unblocked status.

    Args:
        batch_user_ids: List of user IDs to check
        client: Auth0 API client
        accumulator: Dictionary to accumulate unblocked users

    Returns:
        dict: Batch processing results for checkpoint update
    """
    batch_unblocked = _check_batch_unblocked_users(batch_user_ids, client)

    accumulator["unblocked_users"].extend(batch_unblocked)

    return {}  # No specific results to track for checkpoint


def _process_check_unblocked_with_checkpoints(
    checkpoint: Checkpoint,
    client: Auth0Client,
    checkpoint_manager: CheckpointManager,
    **_kwargs: Any,
) -> str | None:
    """Process check unblocked users with checkpoints.

    Called via _execute_with_checkpoints which unpacks ProcessingConfig params
    as keyword arguments. Unused params are absorbed by **_kwargs.

    Args:
        checkpoint: Checkpoint to process
        client: Auth0 API client
        checkpoint_manager: Checkpoint manager instance
        **_kwargs: Additional params from ProcessingConfig (unused by this operation)

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    # Initialize results accumulator
    results_accumulator: dict[str, list[str]] = {"unblocked_users": []}

    # Process with checkpoint support
    checkpoint_result = _process_batch_items_with_checkpoints(
        checkpoint,
        checkpoint_manager,
        _process_check_unblocked_batch,
        "check_unblocked_users",
        client,
        results_accumulator,
    )

    if checkpoint_result is not None:
        return checkpoint_result

    # Display results
    _display_check_unblocked_results(results_accumulator["unblocked_users"])
    return None


def _display_check_unblocked_results(unblocked_users: list[str]) -> None:
    """Display results of check unblocked operation.

    Args:
        unblocked_users: List of unblocked user IDs
    """
    if unblocked_users:
        print_warning(
            f"Found {len(unblocked_users)} unblocked users:",
            count=len(unblocked_users),
            operation="check_unblocked",
        )
        for user_id in unblocked_users:
            print_info(f"  {user_id}", user_id=user_id, status="unblocked")
    else:
        print_info("All users are blocked.", operation="check_unblocked")


def _check_batch_unblocked_users(user_ids: list[str], client: Auth0Client) -> list[str]:
    """Check a batch of users for unblocked status.

    Args:
        user_ids: List of Auth0 user IDs to check
        client: Auth0 API client

    Returns:
        List[str]: List of unblocked user IDs
    """
    unblocked = []

    with live_progress(len(user_ids), "Checking users") as advance:
        for user_id in user_ids:
            if shutdown_requested():
                break

            encoded_id = secure_url_encode(user_id, "user ID")
            result = client.get_user(encoded_id)

            if result.success and isinstance(result.data, dict):
                if not result.data.get("blocked", False):
                    unblocked.append(user_id)
            elif result.success:
                print_error(
                    f"Unexpected response format for user {user_id}: {type(result.data)}",
                    user_id=user_id,
                    operation="check_blocked",
                )
            else:
                print_error(
                    f"Error checking user {user_id}: {result.error_message}",
                    user_id=user_id,
                    operation="check_blocked",
                )

            advance()

    return unblocked
