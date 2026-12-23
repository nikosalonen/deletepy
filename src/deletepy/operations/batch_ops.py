"""Batch processing operations for Auth0 user management."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.auth0_client import Auth0Client
from ..core.exceptions import AuthenticationError, UserLookupError
from ..models.checkpoint import (
    Checkpoint,
    CheckpointStatus,
    OperationType,
    ProcessingResults,
)
from ..utils.checkpoint_manager import CheckpointManager
from ..utils.checkpoint_utils import (
    CheckpointConfig,
    load_or_create_checkpoint,
    save_checkpoint_or_stop,
)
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
from ..utils.logging_utils import user_output
from ..utils.output import print_error, print_info, print_success, print_warning
from ..utils.url_utils import secure_url_encode
from ..utils.validators import SecurityValidator
from .user_ops import delete_user, get_user_details, unlink_user_identity

# Provider of every database (username and password) identity, whatever the
# connection is named. These are never social identities.
_DATABASE_PROVIDER = "auth0"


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
                else _database_reason(user)
            )
            auth0_main_protected.append(_create_user_record(user, reason))

    return users_to_delete, identities_to_unlink, auth0_main_protected


def _database_reason(user: dict[str, Any]) -> str:
    """Say which database identity protects the user."""
    if _has_database_main_identity(user.get("identities", [])):
        return "Database main identity"
    return "The ID belongs to a database identity"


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

    matching_identity = _find_matching_identity(
        identities, social_id, user.get("social_provider")
    )
    # Without a provider there is no safe unlink path, so leave the user alone
    if not matching_identity or not matching_identity.get("provider"):
        return "skip"

    # The ID can also be the ID of a database account. That is never the
    # social identity this command is about, so don't delete or unlink it.
    if matching_identity["provider"] == _DATABASE_PROVIDER:
        return "protected"

    if _is_main_identity(identities):
        # Only one identity - this is the main identity
        return "delete" if auto_delete else "protected"

    # Multiple identities - protect users whose main account is a database one
    if _has_database_main_identity(identities):
        return "protected"
    return "unlink"


def _find_matching_identity(
    identities: list[dict[str, Any]], social_id: str, provider: str | None = None
) -> dict[str, Any] | None:
    """Find the identity matching the given social ID.

    Args:
        identities: List of user identities
        social_id: Social media ID to match
        provider: Only match identities of this provider, or None for any

    Returns:
        dict | None: Matching identity or None if not found. A database
        identity is returned only if no social one matches.
    """
    matches = [
        identity
        for identity in identities
        if identity.get("user_id") == social_id
        and (provider is None or identity.get("provider") == provider)
    ]
    social = [i for i in matches if i.get("provider") != _DATABASE_PROVIDER]
    return next(iter(social or matches), None)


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
        main_identity.get("provider") == _DATABASE_PROVIDER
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
    matching_identity = _find_matching_identity(
        identities, social_id, user.get("social_provider")
    )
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
    warn_about_shared_ids(users_to_delete + identities_to_unlink)


def _print_search_summary(
    total_ids: int, found_users: list[dict[str, Any]], not_found_ids: list[str]
) -> None:
    """Print basic search results summary.

    Args:
        total_ids: Total number of social IDs searched
        found_users: All users found with any of the social IDs
        not_found_ids: Social IDs that were not found
    """
    user_output("\nSearch Results Summary:", style="header")
    user_output(f"Total social IDs searched: {total_ids}")
    user_output(f"Users found: {len(found_users)}")
    user_output(f"Social IDs not found: {len(not_found_ids)}")


def _print_not_found_ids(not_found_ids: list[str]) -> None:
    """Print list of social IDs that were not found.

    Args:
        not_found_ids: Social IDs that were not found
    """
    if not_found_ids:
        user_output("\nSocial IDs not found:", style="warning")
        for social_id in not_found_ids:
            user_output(f"  {social_id}")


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
    user_output("\nUser Categories:", style="header")
    user_output(f"  Users to delete: {len(users_to_delete)}")
    user_output(f"  Identities to unlink: {len(identities_to_unlink)}")
    user_output(f"  Protected users: {len(auth0_main_protected)}")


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
    _print_user_list("\nUsers that will be deleted:", users_to_delete)
    _print_user_list("\nUsers where identities will be unlinked:", identities_to_unlink)
    _print_user_list(
        "\nProtected users (database account) are skipped. "
        "Their identities stay as they are:",
        auth0_main_protected,
    )


def _print_user_list(header: str, user_list: list[dict[str, Any]]) -> None:
    """Print a header and one line per user. Prints nothing for an empty list."""
    if not user_list:
        return
    user_output(header, style="warning")
    for user in user_list:
        user_output(f"  {user['user_id']} ({user['email']}) - {user['reason']}")


def warn_about_shared_ids(user_records: list[dict[str, Any]]) -> None:
    """Warn when one social ID matched accounts at more than one provider.

    Providers hand out IDs independently, so the same short number can belong
    to different people at different providers.

    Args:
        user_records: Users that would be deleted or unlinked
    """
    providers_by_id: dict[str, set[str]] = {}
    for user in user_records:
        providers_by_id.setdefault(user["social_id"], set()).add(
            user["matching_provider"]
        )
    shared = {i: names for i, names in providers_by_id.items() if len(names) > 1}
    if not shared:
        return
    user_output(
        "\nThese IDs exist at several providers, so they may belong to different "
        "people. Use --provider to pick one:",
        style="warning",
    )
    for social_id, names in shared.items():
        user_output(f"  {social_id}: {', '.join(sorted(names))}")


def _handle_auto_delete_operations(
    users_to_delete: list[dict[str, Any]],
    identities_to_unlink: list[dict[str, Any]],
    client: Auth0Client,
    env: str = "dev",
    auto_delete: bool = True,
) -> list[str] | None:
    """Handle automatic deletion and unlinking operations.

    Args:
        users_to_delete: Users that should be deleted
        identities_to_unlink: Users where identities should be unlinked
        client: Auth0 API client
        env: Environment (dev/prod) for confirmation prompts
        auto_delete: Whether to perform automatic operations

    Returns:
        list[str] | None: One line for each delete, unlink or cleanup that
        failed, or None if the user declined the production prompt
    """
    total_operations = len(users_to_delete) + len(identities_to_unlink)

    if total_operations == 0:
        # Not a success message: protected users may still have the social
        # identity linked.
        user_output("\nNo users to delete or unlink.")
        return []

    if auto_delete:
        if env != "dev" and not _confirm_unlink_in_production(
            client, len(users_to_delete), len(identities_to_unlink)
        ):
            return None

        deletion_results = _handle_user_deletions(users_to_delete, client)
        unlinking_results = _handle_identity_unlinking(identities_to_unlink, client)

        _print_operations_summary(
            deletion_results, unlinking_results, users_to_delete, identities_to_unlink
        )
        return [*deletion_results["failures"], *unlinking_results["failures"]]

    _print_disabled_operations_notice(
        total_operations, users_to_delete, identities_to_unlink
    )
    return []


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
) -> dict[str, Any]:
    """Handle deletion of users marked for deletion.

    Args:
        users_to_delete: List of users to delete
        client: Auth0 API client

    Returns:
        dict: Results with deleted_count, already_deleted, failed_deletions
        and failures (one line for each user that was not deleted)
    """
    results: dict[str, Any] = {
        "deleted_count": 0,
        "already_deleted": 0,
        "failed_deletions": 0,
        "failures": [],
    }

    if not users_to_delete:
        return results

    print_info(
        f"\nDeleting {len(users_to_delete)} users...",
        count=len(users_to_delete),
        operation="delete_users",
    )

    with live_progress(len(users_to_delete), "Deleting users") as advance:
        for user in users_to_delete:
            if shutdown_requested():
                break

            _delete_if_unchanged(user, client, results)
            advance()
    return results


def _delete_if_unchanged(
    user: dict[str, Any], client: Auth0Client, results: dict[str, Any]
) -> None:
    """Delete a user, unless they no longer qualify for it.

    The search result can be hours old in a large run. A user who has linked
    another identity since then must keep their account.

    Args:
        user: User record from the search
        client: Auth0 API client
        results: Results dictionary to update
    """
    user_id = user["user_id"]
    try:
        current = get_user_details(user_id, client)
        if current is None:
            results["already_deleted"] += 1
            return
        current["social_id"] = user["social_id"]
        current["social_provider"] = user["matching_provider"]
        if _determine_user_category(current, auto_delete=True) != "delete":
            problem = "not deleted, its identities no longer match the search result"
        elif delete_user(user_id, client):
            results["deleted_count"] += 1
            return
        else:
            problem = "not deleted"
    except (UserLookupError, ValueError) as e:
        problem = f"not deleted ({e})"
    _record_failure(results, "failed_deletions", f"{user_id}: {problem}")


def _record_failure(results: dict[str, Any], counter: str, line: str) -> None:
    """Count a failed change, and keep a line that says what is left to do."""
    results[counter] += 1
    results["failures"].append(line)


def _handle_identity_unlinking(
    identities_to_unlink: list[dict[str, Any]], client: Auth0Client
) -> dict[str, Any]:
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
        dict: Counts, and failures (one line per change that did not succeed)
    """
    results: dict[str, Any] = {
        "unlinked_count": 0,
        "failed_unlinks": 0,
        "orphaned_users_deleted": 0,
        "orphaned_users_failed": 0,
        "orphaned_users_lookup_failed": 0,
        "failures": [],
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
    results: dict[str, Any],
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
    failure = f"{user['user_id']}: {provider} identity {social_id} not unlinked"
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
            _record_failure(results, "failed_unlinks", failure)
    except AuthenticationError:
        raise
    except Exception as e:
        print_error(
            f"\nFailed to unlink identity {user['social_id']} from user {user['user_id']}: {e}",
            user_id=user["user_id"],
            social_id=user["social_id"],
            operation="unlink_identity",
        )
        _record_failure(results, "failed_unlinks", failure)


def _delete_orphaned_user_if_empty(
    user_id: str, client: Auth0Client, results: dict[str, Any]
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
        _record_failure(
            results,
            "orphaned_users_lookup_failed",
            f"{user_id}: unlinked, but could not check if any identity is left",
        )
        return
    if remaining_identities == 0:
        _delete_orphaned_user(user_id, client, results)


def _delete_orphaned_user(
    user_id: str, client: Auth0Client, results: dict[str, Any]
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
        _record_failure(
            results,
            "orphaned_users_failed",
            f"{user_id}: has no identities left, but was not deleted",
        )


def _sweep_detached_social_users(
    detached_targets: list[tuple[str, str]],
    client: Auth0Client,
    results: dict[str, Any],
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
    results: dict[str, Any],
) -> None:
    """Look up a detached user by constructed user_id and delete if present.

    Args:
        provider: Identity provider from the original identity (e.g. "google-oauth2")
        social_id: Social media ID
        client: Auth0 API client
        results: Results dictionary to update
    """
    user_id = f"{provider}|{social_id}"
    unknown = f"{user_id}: could not check if this detached account still exists"
    try:
        encoded_id = secure_url_encode(user_id, "user ID")
    except ValueError as e:
        # Its state is unknown, so count it with the other lookup failures
        print_error(
            f"Cannot look up detached user {user_id}: {e}",
            user_id=user_id,
            operation="lookup_detached_user",
        )
        _record_failure(results, "orphaned_users_lookup_failed", unknown)
        return
    result = client.get_user(encoded_id)

    if result.success:
        if delete_user(user_id, client):
            results["orphaned_users_deleted"] += 1
        else:
            line = f"{user_id}: detached account not deleted"
            _record_failure(results, "orphaned_users_failed", line)
        return

    if result.status_code == 404:
        return

    # Counted apart from delete failures, because the user's state is unknown.
    # The client has already retried 429 and 5xx answers.
    error_detail = result.error_message or f"HTTP {result.status_code}"
    print_error(
        f"Error looking up detached user {user_id}: {error_detail}",
        user_id=user_id,
        social_id=social_id,
        operation="lookup_detached_user",
    )
    _record_failure(results, "orphaned_users_lookup_failed", unknown)


def _print_operations_summary(
    deletion_results: dict[str, Any],
    unlinking_results: dict[str, Any],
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
    user_output("\nOperations Summary:", style="header")

    if users_to_delete:
        user_output(f"Users deleted: {deletion_results['deleted_count']}")
        user_output(f"Failed deletions: {deletion_results['failed_deletions']}")
        if deletion_results["already_deleted"]:
            user_output(f"Already deleted: {deletion_results['already_deleted']}")

    if identities_to_unlink:
        user_output(f"Identities unlinked: {unlinking_results['unlinked_count']}")
        user_output(f"Failed unlinks: {unlinking_results['failed_unlinks']}")

        for key, label in (
            ("orphaned_users_deleted", "Orphaned users deleted"),
            ("orphaned_users_failed", "Failed orphaned user deletions"),
            (
                "orphaned_users_lookup_failed",
                "Orphaned user lookups failed (state unknown, re-run recommended)",
            ),
        ):
            if unlinking_results.get(key, 0) > 0:
                user_output(f"{label}: {unlinking_results[key]}")

    failures = deletion_results["failures"] + unlinking_results["failures"]
    if failures:
        user_output(f"\nFailed changes ({len(failures)}):", style="error")
        for line in failures:
            user_output(f"  {line}")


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
    user_output(
        f"\nNote: {total_operations} operations found, but auto_delete is disabled.",
        style="warning",
    )
    user_output(f"- {len(users_to_delete)} users would be deleted")
    user_output(f"- {len(identities_to_unlink)} identities would be unlinked")


def _get_user_identity_count(user_id: str, client: Auth0Client) -> int | None:
    """Get the number of identities for a user.

    Args:
        user_id: Auth0 user ID
        client: Auth0 API client

    Returns:
        int: Number of identities for the user, or None if it is unknown,
        because the request failed or the response has no identities list. The
        caller deletes users with 0 identities, so unknown must never be 0.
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
    identities = user_data.get("identities")
    if not isinstance(identities, list):
        print_error(
            f"Auth0 returned no identities list for {user_id}, so the user is kept",
            user_id=user_id,
            operation="get_user_identity_count",
        )
        return None
    return len(identities)


def _execute_batch_processing_loop(
    remaining_items: list[str],
    batch_size: int,
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    batch_processor_func: Callable[..., dict[str, Any]],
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
        save_checkpoint_or_stop(checkpoint_manager, checkpoint)

    return None  # Completed successfully


def _process_batch_items_with_checkpoints(
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
    batch_processor_func: Callable[..., dict[str, Any]],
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
    save_checkpoint_or_stop(checkpoint_manager, checkpoint)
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
        additional_params=exec_config.processing_config.custom_params,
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
    provider: str | None = None,
) -> str | None:
    """Find Auth0 users with social media IDs and optionally delete them with checkpointing.

    Args:
        social_ids: List of social media IDs to search for
        config: Configuration for checkpoint operations (token, base_url, env, etc.)
        auto_delete: Whether to automatically delete users with main identity matches
        provider: Only match identities of this provider (e.g. "facebook").
            Saved in the checkpoint, and the saved value is used on resume.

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
        processing_config=ProcessingConfig(custom_params={"provider": provider}),
    )


def _process_social_search_batch(
    batch_social_ids: list[str], client: Auth0Client, provider: str | None
) -> dict[str, Any]:
    """Search a batch of social IDs.

    Args:
        batch_social_ids: Batch of social IDs to process
        client: Auth0 API client
        provider: Only match identities of this provider, or None for any

    Returns:
        dict: Results to merge into the checkpoint
    """
    found_users, not_found_ids, failed_ids = search_batch_social_ids(
        batch_social_ids, client, provider
    )
    return {
        "processed_count": len(batch_social_ids) - len(failed_ids),
        "error_count": len(failed_ids),
        "found_users": [_user_to_save(user) for user in found_users],
        "not_found_users": not_found_ids,
        "failed_users": failed_ids,
    }


def _user_to_save(user: dict[str, Any]) -> dict[str, Any]:
    """Keep only the fields the unlink needs, not the user's whole profile."""
    identity_keys = ("provider", "user_id", "connection", "isSocial")
    return {
        "user_id": user.get("user_id", ""),
        "email": user.get("email", ""),
        "social_id": user["social_id"],
        "social_provider": user.get("social_provider"),
        "identities": [
            {key: identity[key] for key in identity_keys if key in identity}
            for identity in user.get("identities", [])
        ],
    }


def _process_social_search_with_checkpoints(
    checkpoint: Checkpoint,
    client: Auth0Client,
    auto_delete: bool,
    checkpoint_manager: CheckpointManager,
    **_kwargs: Any,
) -> str | None:
    """Look up every social ID, then delete or unlink the users that were found.

    Called via _execute_with_checkpoints which unpacks ProcessingConfig params
    as keyword arguments. Unused params are absorbed by **_kwargs.

    Args:
        checkpoint: Checkpoint to process
        client: Auth0 API client
        auto_delete: Whether to auto-delete users
        checkpoint_manager: Checkpoint manager instance
        **_kwargs: Additional params from ProcessingConfig (unused by this operation)

    Returns:
        Optional[str]: Checkpoint ID if operation was interrupted, None if completed
    """
    if not checkpoint.changes_pending:
        # An older version saved which IDs were searched, but not the users it
        # found, so those IDs are searched again. A new run has none.
        checkpoint.start_over()
        checkpoint.changes_pending = True
    results = checkpoint.results
    saved_count = len(results.found_users)

    stopped_id = _execute_batch_processing_loop(
        checkpoint.remaining_items.copy(),
        checkpoint.progress.batch_size,
        checkpoint,
        checkpoint_manager,
        _process_social_search_batch,
        "Social search",
        client,
        (checkpoint.config.additional_params or {}).get("provider"),
    )
    if stopped_id is not None:
        return stopped_id

    # Users found by an earlier session may have changed since then
    found_users, unchecked_users = _look_up_saved_users(
        results.found_users[:saved_count], client
    )
    found_users += results.found_users[saved_count:]
    failures = _change_found_users(found_users, checkpoint, client, auto_delete)
    return _finish_social_unlink(
        failures, unchecked_users, checkpoint, checkpoint_manager
    )


def _finish_social_unlink(
    failures: list[str] | None,
    unchecked_users: list[dict[str, Any]],
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
) -> str | None:
    """Save the outcome of the changes.

    Args:
        failures: One line per failed change, or None if the user declined
        unchecked_users: Saved users whose lookup failed, so nothing was changed
        checkpoint: Checkpoint to update
        checkpoint_manager: Checkpoint manager instance

    Returns:
        Optional[str]: Checkpoint ID if users are left for a resume, otherwise
        None
    """
    if failures is None:
        checkpoint_manager.mark_checkpoint_cancelled(checkpoint)
        save_checkpoint_or_stop(checkpoint_manager, checkpoint)
        return None

    results = checkpoint.results
    results.failed_social_changes += failures
    results.error_count += len(failures)
    # One ID can match several users, so there can be more failures than IDs
    results.processed_count = max(0, results.processed_count - len(failures))
    results.found_users = unchecked_users
    if unchecked_users:
        _keep_unchecked_users(unchecked_users, checkpoint, checkpoint_manager)
        return checkpoint.checkpoint_id

    checkpoint.changes_pending = False
    _finalize_checkpoint_completion(checkpoint, checkpoint_manager, "Social search")
    return None


def _keep_unchecked_users(
    unchecked_users: list[dict[str, Any]],
    checkpoint: Checkpoint,
    checkpoint_manager: CheckpointManager,
) -> None:
    """List the users left unchanged, and keep the run open for a resume."""
    reason = "Users that could not be checked again, so they were not changed"
    user_output(f"\n{reason} ({len(unchecked_users)}):", style="error")
    for user in unchecked_users:
        user_output(f"  {user['user_id']}")
    checkpoint_manager.mark_checkpoint_failed(checkpoint, reason)
    checkpoint_manager.save_checkpoint(checkpoint)


def _look_up_saved_users(
    saved_users: list[dict[str, Any]], client: Auth0Client
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read the current state of users that an earlier session found.

    Users who are already deleted drop out. If a user's social identity is
    already unlinked, the detached account it left behind takes their place.

    Args:
        saved_users: Users from the checkpoint
        client: Auth0 API client

    Returns:
        Tuple of (current_users, unchecked_users): users that still need a
        change, and saved users whose lookup failed
    """
    current_users = []
    unchecked_users = []
    with live_progress(len(saved_users), "Checking users again") as advance:
        for saved in saved_users:
            try:
                user = _current_state_of(saved, client)
            except UserLookupError as e:
                print_error(str(e), user_id=saved["user_id"], operation="social_unlink")
                unchecked_users.append(saved)
                user = None
            except ValueError:
                # An ID the tool can't handle. Trying again won't help, so let
                # the delete or unlink report it as failed.
                user = saved
            if user is not None:
                current_users.append(user)
            advance()
    return current_users, unchecked_users


def _current_state_of(
    saved: dict[str, Any], client: Auth0Client
) -> dict[str, Any] | None:
    """Fetch a saved user, or the detached account if it was already unlinked."""
    match_args = (saved["social_id"], saved["social_provider"])
    user = get_user_details(saved["user_id"], client)
    if user and not _find_matching_identity(user.get("identities", []), *match_args):
        unlinked = _find_matching_identity(saved["identities"], *match_args) or {}
        user = get_user_details(
            f"{unlinked.get('provider')}|{saved['social_id']}", client
        )
    if not user:
        return None
    return _user_to_save(
        {
            **user,
            "social_id": saved["social_id"],
            "social_provider": saved["social_provider"],
        }
    )


def _change_found_users(
    found_users: list[dict[str, Any]],
    checkpoint: Checkpoint,
    client: Auth0Client,
    auto_delete: bool,
) -> list[str] | None:
    """Show what was found, then delete and unlink.

    Args:
        found_users: All users found during search
        checkpoint: Current checkpoint
        client: Auth0 API client
        auto_delete: Whether to auto-delete users

    Returns:
        list[str] | None: One line per failed change, or None if the user
        declined
    """
    users_to_delete, identities_to_unlink, auth0_main_protected = categorize_users(
        found_users, auto_delete
    )
    _display_search_results(
        len(checkpoint.processed_items) + len(checkpoint.remaining_items),
        found_users,
        checkpoint.results.not_found_users,
        users_to_delete,
        identities_to_unlink,
        auth0_main_protected,
        auto_delete,
    )
    _print_failed_ids("Social IDs that could not be looked up", checkpoint.results)
    return _handle_auto_delete_operations(
        users_to_delete,
        identities_to_unlink,
        client,
        client.context.env,
        auto_delete,
    )


def _print_failed_ids(title: str, results: ProcessingResults) -> None:
    """List the inputs whose lookup failed. Prints nothing if there are none."""
    if results.failed_users:
        user_output(f"\n{title} ({len(results.failed_users)}):", style="error")
        for item in results.failed_users:
            user_output(f"  {item}")


def search_batch_social_ids(
    social_ids: list[str], client: Auth0Client, provider: str | None = None
) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """Search for users with a batch of social media IDs.

    Args:
        social_ids: List of social media IDs to search for
        client: Auth0 API client
        provider: Only match identities of this provider, or None for any

    Returns:
        Tuple of (found_users, not_found_ids, failed_ids). A failed ID could
        not be looked up, so it is unknown whether a user has it.
    """
    found_users: list[dict[str, Any]] = []
    not_found_ids: list[str] = []
    failed_ids: list[str] = []

    with live_progress(len(social_ids), "Searching social IDs") as advance:
        for social_id in social_ids:
            if shutdown_requested():
                break

            social_id = SecurityValidator.sanitize_user_input(social_id)
            if not social_id:
                advance()
                continue

            try:
                users_found = _search_single_social_id(social_id, client, provider)
            except UserLookupError as e:
                print_error(str(e), social_id=social_id, operation="social_search")
                failed_ids.append(social_id)
                advance()
                continue

            # Remember what each user was matched by, for later processing
            for user in users_found:
                user.update(social_id=social_id, social_provider=provider)
            found_users.extend(users_found)
            if not users_found:
                not_found_ids.append(social_id)

            advance()
    return found_users, not_found_ids, failed_ids


def _search_single_social_id(
    social_id: str, client: Auth0Client, provider: str | None = None
) -> list[dict[str, Any]]:
    """Search for users with a specific social media ID.

    Args:
        social_id: The social media ID to search for
        client: Auth0 API client
        provider: Only match identities of this provider, or None for any

    Returns:
        List[Dict[str, Any]]: List of users found with this social ID

    Raises:
        UserLookupError: If the search failed
    """
    query = f'identities.user_id:"{social_id}"'
    if provider:
        query += f' AND identities.provider:"{provider}"'
    result = client.search_users(query)

    if not result.success or not isinstance(result.data, dict):
        raise UserLookupError(
            f"Could not search for social ID {social_id}",
            result.error_message or "unreadable response",
        )

    # The query matches the ID and the provider separately, so check that one
    # and the same identity has both
    return [
        user
        for user in result.data.get("users", [])
        if isinstance(user.get("identities"), list)
        and _find_matching_identity(user["identities"], social_id, provider)
    ]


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
    checkpoint_result = _process_batch_items_with_checkpoints(
        checkpoint,
        checkpoint_manager,
        _check_batch_unblocked_users,
        "check_unblocked_users",
        client,
    )

    if checkpoint_result is not None:
        return checkpoint_result

    _display_check_unblocked_results(checkpoint.results)
    return None


def _display_check_unblocked_results(results: ProcessingResults) -> None:
    """Display results of check unblocked operation.

    Args:
        results: Checkpoint results, which also cover earlier sessions of a
            resumed run
    """
    if results.unblocked_users:
        user_output(
            f"\nFound {len(results.unblocked_users)} unblocked users:",
            style="warning",
        )
        for user_id in results.unblocked_users:
            user_output(f"  {user_id}")

    skipped = [
        *(f"{item} (not a user ID)" for item in results.invalid_user_ids),
        *(f"{item} (no such user)" for item in results.not_found_users),
    ]
    if skipped:
        user_output(f"\nSkipped ({len(skipped)}):", style="warning")
        for line in skipped:
            user_output(f"  {line}")
    _print_failed_ids("Users that could not be checked", results)

    if not results.unblocked_users:
        if skipped or results.failed_users:
            user_output("\nNone of the users that could be checked are unblocked.")
        else:
            user_output("\nAll users are blocked.", style="success")


def _check_batch_unblocked_users(
    user_ids: list[str], client: Auth0Client
) -> dict[str, list[str]]:
    """Check a batch of users for unblocked status.

    Args:
        user_ids: List of Auth0 user IDs to check
        client: Auth0 API client

    Returns:
        dict: Unblocked users, plus the lines that could not be checked, in
        the shape of the checkpoint results
    """
    results: dict[str, list[str]] = {
        "unblocked_users": [],
        "invalid_user_ids": [],
        "not_found_users": [],
        "failed_users": [],
    }

    with live_progress(len(user_ids), "Checking users") as advance:
        for user_id in user_ids:
            if shutdown_requested():
                break

            try:
                user = get_user_details(user_id, client)
                if user is None:
                    results["not_found_users"].append(user_id)
                elif not user.get("blocked", False):
                    results["unblocked_users"].append(user_id)
            except UserLookupError as e:
                print_error(str(e), user_id=user_id, operation="check_blocked")
                results["failed_users"].append(user_id)
            except ValueError:
                # An email or a malformed ID. Skip the line, not the whole run.
                results["invalid_user_ids"].append(user_id)

            advance()

    return results
