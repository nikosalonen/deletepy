from unittest.mock import MagicMock, call, patch

import pytest

from src.deletepy.core.auth0_client import APIResponse, Auth0Client
from src.deletepy.core.exceptions import UserLookupError
from src.deletepy.operations.user_ops import (
    UserOperationOptions,
    _execute_user_operation,
    _fetch_users_by_email,
    batch_user_operations_with_checkpoints,
    block_user,
    delete_user,
    get_user_details,
    get_user_email,
    get_user_id_from_email,
    revoke_user_grants,
    revoke_user_sessions,
    set_requires_additional_verification,
    unlink_user_identity,
)


def _make_client() -> MagicMock:
    """Create a mock Auth0Client for testing."""
    return MagicMock(spec=Auth0Client)


def test_delete_user():
    client = _make_client()

    # Mock get_user_sessions (called by revoke_user_sessions via _fetch_user_sessions)
    # Return no sessions so the session revocation path is simple
    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )

    # Mock delete_user response
    client.delete_user.return_value = APIResponse(success=True, status_code=204)

    result = delete_user("auth0|test_user_id", client)

    assert result is True

    # Verify get_user_sessions was called with encoded user ID
    client.get_user_sessions.assert_called_once_with("auth0%7Ctest_user_id")

    # Verify delete_user was called with encoded user ID
    client.delete_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_delete_user_failure():
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )
    client.delete_user.return_value = APIResponse(
        success=False, status_code=500, error_message="Internal server error"
    )

    result = delete_user("auth0|test_user_id", client)

    assert result is False
    client.delete_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_block_user():
    client = _make_client()

    # Mock session and grant revocation
    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )
    client.delete_user_grants.return_value = APIResponse(success=True, status_code=204)

    # Mock block_user response
    client.block_user.return_value = APIResponse(success=True, status_code=200)

    result = block_user("auth0|test_user_id", client)

    assert result is True

    # Verify revoke_user_sessions was triggered (get_user_sessions called)
    client.get_user_sessions.assert_called_once_with("auth0%7Ctest_user_id")

    # Verify revoke_user_grants was triggered (delete_user_grants called)
    client.delete_user_grants.assert_called_once_with("auth0|test_user_id")

    # Verify block_user was called with encoded user ID
    client.block_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_block_user_failure():
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )
    client.delete_user_grants.return_value = APIResponse(success=True, status_code=204)
    client.block_user.return_value = APIResponse(
        success=False, status_code=400, error_message="Bad request"
    )

    result = block_user("auth0|test_user_id", client)

    assert result is False
    client.block_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_block_user_fails_when_grant_revocation_fails():
    """The user is blocked, but the result reports the failed grant revocation."""
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )
    client.delete_user_grants.return_value = APIResponse(
        success=False, status_code=500, error_message="Server error"
    )
    client.block_user.return_value = APIResponse(success=True, status_code=200)

    result = block_user("auth0|test_user_id", client)

    assert result is False
    client.block_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_block_user_fails_when_session_revocation_fails():
    """The user is blocked, but the result reports the failed session revocation."""
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=False, status_code=500, error_message="Server error"
    )
    client.delete_user_grants.return_value = APIResponse(success=True, status_code=204)
    client.block_user.return_value = APIResponse(success=True, status_code=200)

    result = block_user("auth0|test_user_id", client)

    assert result is False
    client.block_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_block_user_with_rotate_password():
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )
    client.delete_user_grants.return_value = APIResponse(success=True, status_code=204)
    client.block_user.return_value = APIResponse(success=True, status_code=200)

    with patch("src.deletepy.operations.user_ops.rotate_user_password") as mock_rotate:
        result = block_user("auth0|test_user_id", client, rotate_password=True)

        assert result is True
        mock_rotate.assert_called_once_with("auth0|test_user_id", client)

    client.block_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_set_requires_additional_verification():
    client = _make_client()

    client.update_user.return_value = APIResponse(success=True, status_code=200)

    result = set_requires_additional_verification("auth0|test_user_id", client)

    assert result is True
    client.update_user.assert_called_once_with(
        "auth0%7Ctest_user_id",
        {"app_metadata": {"requiresAdditionalVerification": True}},
    )


def test_set_requires_additional_verification_failure():
    client = _make_client()

    client.update_user.return_value = APIResponse(
        success=False, status_code=400, error_message="Bad request"
    )

    result = set_requires_additional_verification("auth0|test_user_id", client)

    assert result is False
    client.update_user.assert_called_once_with(
        "auth0%7Ctest_user_id",
        {"app_metadata": {"requiresAdditionalVerification": True}},
    )


def test_execute_user_operation_force_otp_revoke_grants():
    client = _make_client()

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification"
        ) as mock_force_otp,
        patch(
            "src.deletepy.operations.user_ops.revoke_user_sessions", return_value=True
        ),
        patch("src.deletepy.operations.user_ops.revoke_user_grants", return_value=True),
    ):
        result = _execute_user_operation(
            "revoke-grants-only",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
        )

        assert result is True
        mock_force_otp.assert_called_once_with("auth0|test_user_id", client)


def test_execute_user_operation_force_otp_skipped_for_delete():
    client = _make_client()

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification"
        ) as mock_force_otp,
        patch("src.deletepy.operations.user_ops.delete_user", return_value=True),
    ):
        result = _execute_user_operation(
            "delete",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
        )

        assert result is True
        mock_force_otp.assert_not_called()


def test_execute_user_operation_force_otp_block():
    """force_otp is applied for the block operation (Gap C)."""
    client = _make_client()

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=True,
        ) as mock_force_otp,
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(True, True),
        ),
    ):
        result = _execute_user_operation(
            "block",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
        )

        assert result is True
        mock_force_otp.assert_called_once_with("auth0|test_user_id", client)


def test_execute_user_operation_force_otp_failure_does_not_gate_success():
    """A failed force_otp PATCH must not fail the primary operation (Gap B)."""
    client = _make_client()
    results: dict = {}

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=False,
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(True, True),
        ),
    ):
        result = _execute_user_operation(
            "block",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
            results,
        )

        # Primary operation still succeeds...
        assert result is True
        # ...but the failure is recorded so it can be surfaced in the summary.
        assert results["force_otp_failed"] == ["auth0|test_user_id"]


def test_execute_user_operation_force_otp_success_not_recorded():
    """A successful force_otp PATCH leaves the failure list untouched."""
    client = _make_client()
    results: dict = {}

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=True,
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(True, True),
        ),
    ):
        result = _execute_user_operation(
            "block",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
            results,
        )

        assert result is True
        assert "force_otp_failed" not in results


def test_execute_user_operation_force_otp_failure_not_recorded_when_primary_fails():
    """force_otp_failed only lists users whose primary operation succeeded.

    The summary bucket reads "primary operation succeeded but the flag could
    not be set", so a user whose block failed must not appear there — that
    failure is already surfaced through the skipped/failed counts.
    """
    client = _make_client()
    results: dict = {}

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=False,
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(False, True),
        ),
    ):
        result = _execute_user_operation(
            "block",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
            results,
        )

        assert result is False
        assert "force_otp_failed" not in results


def test_batch_force_otp_persisted_in_checkpoint_config():
    """force_otp is written into the checkpoint's additional_params (Gap A)."""
    client = _make_client()

    with (
        patch(
            "src.deletepy.operations.user_ops.load_or_create_checkpoint"
        ) as mock_load,
        patch(
            "src.deletepy.operations.user_ops."
            "_process_batch_user_operations_with_checkpoints",
            return_value=None,
        ) as mock_process,
    ):
        checkpoint_result = MagicMock()
        checkpoint_result.is_resuming = False
        checkpoint_result.checkpoint = MagicMock()
        checkpoint_result.checkpoint_manager = MagicMock()
        mock_load.return_value = checkpoint_result

        batch_user_operations_with_checkpoints(
            user_ids=["auth0|1"],
            client=client,
            operation="block",
            env="dev",
            options=UserOperationOptions(force_otp=True),
        )

        config = mock_load.call_args.kwargs["config"]
        assert config.additional_params["force_otp"] is True
        # And it is threaded into the processing options.
        assert mock_process.call_args.kwargs["options"].force_otp is True


def test_batch_force_otp_restored_from_checkpoint_on_resume():
    """Persisted force_otp wins over the caller's value when resuming (Gap A)."""
    client = _make_client()

    with (
        patch(
            "src.deletepy.operations.user_ops.load_or_create_checkpoint"
        ) as mock_load,
        patch(
            "src.deletepy.operations.user_ops."
            "_process_batch_user_operations_with_checkpoints",
            return_value=None,
        ) as mock_process,
    ):
        checkpoint = MagicMock()
        checkpoint.config.environment = "dev"
        checkpoint.config.additional_params = {
            "operation": "block",
            "rotate_password": False,
            "force_otp": True,
        }
        checkpoint_result = MagicMock()
        checkpoint_result.is_resuming = True
        checkpoint_result.checkpoint = checkpoint
        checkpoint_result.checkpoint_manager = MagicMock()
        mock_load.return_value = checkpoint_result

        # Caller passes force_otp=False, but the persisted True must win.
        batch_user_operations_with_checkpoints(
            user_ids=["auth0|1"],
            client=client,
            operation="block",
            env="dev",
            resume_checkpoint_id="cp-123",
            options=UserOperationOptions(force_otp=False),
        )

        assert mock_process.call_args.kwargs["options"].force_otp is True


def test_get_user_id_from_email():
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=[{"user_id": "test_user_id"}],
    )

    result = get_user_id_from_email("test@example.com", client)

    assert result == ["test_user_id"]
    client.get_users_by_email.assert_called_once_with("test@example.com")


def test_get_user_id_from_email_multiple_users():
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=[
            {"user_id": "test_user_id_1"},
            {"user_id": "test_user_id_2"},
        ],
    )

    result = get_user_id_from_email("test@example.com", client)

    assert result == ["test_user_id_1", "test_user_id_2"]
    client.get_users_by_email.assert_called_once_with("test@example.com")


def test_get_user_id_from_email_not_found():
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=[],
    )

    result = get_user_id_from_email("test@example.com", client)

    assert result is None


def test_get_user_id_from_email_with_connection_filter():
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=[
            {
                "user_id": "auth0|user1",
                "identities": [{"connection": "Username-Password-Authentication"}],
            },
            {
                "user_id": "google-oauth2|user2",
                "identities": [{"connection": "google-oauth2"}],
            },
        ],
    )

    result = get_user_id_from_email(
        "test@example.com", client, connection="google-oauth2"
    )

    assert result == ["google-oauth2|user2"]


def test_get_user_id_from_email_api_failure():
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=False,
        status_code=500,
        error_message="Internal server error",
    )

    with pytest.raises(UserLookupError):
        get_user_id_from_email("test@example.com", client)


def test_fetch_users_by_email_empty_response():
    """Test _fetch_users_by_email handles empty response array consistently."""
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=[],
    )

    result = _fetch_users_by_email("test@example.com", client)

    assert result == []  # Should return empty list, not None
    client.get_users_by_email.assert_called_once_with("test@example.com")


def test_fetch_users_by_email_none_response():
    """A response without a list says nothing about whether the user exists."""
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=None,
    )

    with pytest.raises(UserLookupError):
        _fetch_users_by_email("test@example.com", client)


def test_fetch_users_by_email_request_failure():
    """Test _fetch_users_by_email handles request failure."""
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=False,
        status_code=0,
        error_message="Connection failed",
    )

    # None or an empty list would read as "no such user"
    with pytest.raises(UserLookupError):
        _fetch_users_by_email("test@example.com", client)


def test_fetch_users_by_email_non_list_response():
    """Test _fetch_users_by_email handles non-list response."""
    client = _make_client()

    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"error": "Invalid request"},
    )

    with pytest.raises(UserLookupError):
        _fetch_users_by_email("test@example.com", client)


def test_fetch_users_by_email_successful_response():
    """Test _fetch_users_by_email handles successful response with users."""
    client = _make_client()

    expected_users = [{"user_id": "test_user_1"}, {"user_id": "test_user_2"}]
    client.get_users_by_email.return_value = APIResponse(
        success=True,
        status_code=200,
        data=expected_users,
    )

    result = _fetch_users_by_email("test@example.com", client)

    assert result == expected_users
    client.get_users_by_email.assert_called_once_with("test@example.com")


def test_revoke_user_sessions():
    client = _make_client()

    # Mock fetching sessions - returns dict with sessions key
    client.get_user_sessions.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"sessions": [{"id": "session1"}, {"id": "session2"}]},
    )

    # Mock deleting sessions
    client.delete_session.return_value = APIResponse(success=True, status_code=204)

    revoke_user_sessions("auth0|test_user_id", client)

    # Verify GET sessions was called with encoded user ID
    client.get_user_sessions.assert_called_once_with("auth0%7Ctest_user_id")

    # Verify DELETE was called for each session
    assert client.delete_session.call_count == 2
    client.delete_session.assert_any_call("session1")
    client.delete_session.assert_any_call("session2")


def test_revoke_user_sessions_no_sessions():
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"sessions": []},
    )

    revoke_user_sessions("auth0|test_user_id", client)

    client.get_user_sessions.assert_called_once_with("auth0%7Ctest_user_id")
    client.delete_session.assert_not_called()


def test_revoke_user_sessions_fetch_failure():
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=False,
        status_code=500,
        error_message="Server error",
    )

    revoke_user_sessions("auth0|test_user_id", client)

    client.get_user_sessions.assert_called_once_with("auth0%7Ctest_user_id")
    client.delete_session.assert_not_called()


def test_revoke_user_sessions_delete_failure():
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"sessions": [{"id": "session1"}]},
    )
    client.delete_session.return_value = APIResponse(
        success=False, status_code=403, error_message="Forbidden"
    )

    result = revoke_user_sessions("auth0|test_user_id", client)

    assert result is False
    client.delete_session.assert_called_once_with("session1")


def test_revoke_user_sessions_session_without_id():
    """A session without an 'id' can't be revoked, so it is a failure."""
    client = _make_client()

    client.get_user_sessions.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"sessions": [{"id": "session1"}, {"no_id": "bad_session"}]},
    )
    client.delete_session.return_value = APIResponse(success=True, status_code=204)

    result = revoke_user_sessions("auth0|test_user_id", client)

    assert result is False
    client.delete_session.assert_called_once_with("session1")


def test_revoke_user_grants():
    client = _make_client()

    client.delete_user_grants.return_value = APIResponse(success=True, status_code=204)

    revoke_user_grants("auth0|test_user_id", client)

    client.delete_user_grants.assert_called_once_with("auth0|test_user_id")


def test_revoke_user_grants_failure():
    client = _make_client()

    client.delete_user_grants.return_value = APIResponse(
        success=False, status_code=500, error_message="Server error"
    )

    # Should not raise, just prints error
    revoke_user_grants("auth0|test_user_id", client)

    client.delete_user_grants.assert_called_once_with("auth0|test_user_id")


def test_get_user_email():
    client = _make_client()

    client.get_user.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"email": "test@example.com"},
    )

    result = get_user_email("auth0|test_user_id", client)

    assert result == "test@example.com"
    client.get_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_get_user_email_not_found():
    client = _make_client()

    client.get_user.return_value = APIResponse(
        success=False,
        status_code=404,
        error_message="User not found",
    )

    result = get_user_email("auth0|test_user_id", client)

    assert result is None


def test_get_user_email_no_email_field():
    client = _make_client()

    client.get_user.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"user_id": "auth0|test_user_id"},
    )

    result = get_user_email("auth0|test_user_id", client)

    assert result is None


def test_get_user_details():
    client = _make_client()

    expected_data = {
        "user_id": "auth0|test_user_id",
        "identities": [{"connection": "test-connection"}],
    }
    client.get_user.return_value = APIResponse(
        success=True,
        status_code=200,
        data=expected_data,
    )

    result = get_user_details("auth0|test_user_id", client)

    assert result == expected_data
    client.get_user.assert_called_once_with("auth0%7Ctest_user_id")


def test_get_user_details_not_found():
    client = _make_client()

    client.get_user.return_value = APIResponse(
        success=False,
        status_code=404,
        error_message="User not found",
    )

    result = get_user_details("auth0|test_user_id", client)

    assert result is None


def test_get_user_details_without_data_is_a_failed_lookup():
    client = _make_client()

    client.get_user.return_value = APIResponse(
        success=True,
        status_code=200,
        data=None,
    )

    with pytest.raises(UserLookupError):
        get_user_details("auth0|test_user_id", client)


def test_unlink_user_identity_success():
    client = _make_client()

    client.unlink_identity.return_value = APIResponse(success=True, status_code=200)

    result = unlink_user_identity("auth0|123", "google-oauth2", "google123", client)

    assert result is True
    client.unlink_identity.assert_called_once_with(
        "auth0%7C123", "google-oauth2", "google123"
    )


def test_unlink_user_identity_failure():
    client = _make_client()

    client.unlink_identity.return_value = APIResponse(
        success=False,
        status_code=400,
        error_message="Bad request",
    )

    result = unlink_user_identity("auth0|123", "google-oauth2", "google123", client)

    assert result is False
    client.unlink_identity.assert_called_once_with(
        "auth0%7C123", "google-oauth2", "google123"
    )


def test_execute_user_operation_records_orphan_when_primary_fails():
    """Flag set + primary failed is recorded so the mutation is not silent.

    The PATCH runs before the primary operation, so a failed block leaves the
    user flagged but not blocked. That user must not disappear into the
    anonymous skipped_count.
    """
    client = _make_client()
    results: dict = {}

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=True,
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(False, True),
        ),
    ):
        ok = _execute_user_operation(
            "block",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
            results,
        )

    assert ok is False
    assert results["force_otp_orphaned"] == ["auth0|test_user_id"]
    assert "force_otp_failed" not in results


def test_execute_user_operation_no_orphan_when_flag_also_failed():
    """Primary failed and flag failed mutates nothing, so nothing is recorded."""
    client = _make_client()
    results: dict = {}

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=False,
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(False, True),
        ),
    ):
        ok = _execute_user_operation(
            "block",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
            results,
        )

    assert ok is False
    assert "force_otp_orphaned" not in results
    assert "force_otp_failed" not in results


def test_execute_user_operation_force_otp_revoke_failure_recorded():
    """revoke-grants-only's compound primary_ok gates recording correctly."""
    client = _make_client()
    results: dict = {}

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=False,
        ),
        patch(
            "src.deletepy.operations.user_ops.revoke_user_sessions", return_value=True
        ),
        patch(
            "src.deletepy.operations.user_ops.revoke_user_grants", return_value=False
        ),
    ):
        ok = _execute_user_operation(
            "revoke-grants-only",
            "auth0|test_user_id",
            client,
            UserOperationOptions(force_otp=True),
            results,
        )

    # grants_ok False => primary failed => flag failure is not claimed as a
    # standalone force-OTP failure, and nothing was mutated to orphan.
    assert ok is False
    assert "force_otp_failed" not in results
    assert "force_otp_orphaned" not in results


def test_set_requires_additional_verification_rejects_bad_id_without_raising():
    """An unencodable user ID returns False rather than aborting the batch."""
    client = _make_client()

    assert set_requires_additional_verification("", client) is False
    client.update_user.assert_not_called()


def test_force_otp_failures_reach_checkpoint_and_summary(tmp_path):
    """End-to-end: a failed flag PATCH reaches checkpoint.results and the summary.

    Covers the batch_results -> tracking_state -> results_update ->
    checkpoint.results -> summary chain, which unit tests on
    _execute_user_operation alone do not exercise.
    """
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    client = _make_client()
    manager = CheckpointManager(checkpoint_dir=str(tmp_path))

    with (
        patch(
            "src.deletepy.operations.user_ops.set_requires_additional_verification",
            return_value=False,
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(True, True),
        ),
        patch(
            "src.deletepy.operations.user_ops._print_user_operation_summary"
        ) as mock_summary,
    ):
        batch_user_operations_with_checkpoints(
            user_ids=["auth0|1", "auth0|2"],
            client=client,
            operation="block",
            env="dev",
            checkpoint_manager=manager,
            options=UserOperationOptions(force_otp=True),
        )

    saved = manager.list_checkpoints()
    assert len(saved) == 1
    checkpoint = manager.load_checkpoint(saved[0].checkpoint_id)
    assert checkpoint.results.force_otp_failed == ["auth0|1", "auth0|2"]

    # And the summary was handed the same (cumulative) list, not an empty one.
    mock_summary.assert_called_once()
    assert mock_summary.call_args.args[6] == ["auth0|1", "auth0|2"]


def test_summary_reports_cumulative_lists_not_session_lists(tmp_path):
    """The summary reads checkpoint.results, so a resume does not under-report.

    tracking_state is reset on every invocation; pairing it with the cumulative
    processed_count would hide failures recorded before the interruption.
    """
    from src.deletepy.models.checkpoint import CheckpointStatus
    from src.deletepy.operations.user_ops import _finalize_batch_processing
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    client = _make_client()
    manager = MagicMock(spec=CheckpointManager)

    checkpoint = MagicMock()
    checkpoint.results.processed_count = 5000
    checkpoint.results.skipped_count = 0
    checkpoint.results.not_found_users = []
    checkpoint.results.invalid_user_ids = []
    checkpoint.results.multiple_users = {}
    checkpoint.results.force_otp_failed = ["auth0|earlier-run"]
    checkpoint.results.force_otp_orphaned = []
    checkpoint.results.failed_users = ["auth0|earlier-failed"]
    checkpoint.results.revocation_incomplete = ["auth0|earlier-partial"]
    checkpoint.results.rotation_failed_users = ["auth0|earlier-password"]
    checkpoint.results.users_without_database = []

    # Empty tracking_state stands in for a resumed run whose own batches were clean.
    tracking_state = {
        "multiple_users": {},
        "not_found_users": [],
        "invalid_user_ids": [],
        "force_otp_failed": [],
        "force_otp_orphaned": [],
        "failed_users": [],
    }

    with (
        patch(
            "src.deletepy.operations.user_ops._print_user_operation_summary"
        ) as mock_summary,
        patch("src.deletepy.operations.user_ops._report_failed_users") as mock_report,
    ):
        _finalize_batch_processing(checkpoint, manager, "block", tracking_state, client)

    assert checkpoint.status == CheckpointStatus.COMPLETED
    assert mock_summary.call_args.args[6] == ["auth0|earlier-run"]
    mock_report.assert_called_once_with(
        checkpoint.results, "block", checkpoint.checkpoint_id
    )


def _summary_output(**kwargs) -> str:
    """Render _print_user_operation_summary and capture its lines."""
    from src.deletepy.operations.user_ops import _print_user_operation_summary

    defaults = {
        "processed_count": 1,
        "skipped_count": 0,
        "not_found_users": [],
        "invalid_user_ids": [],
        "multiple_users": {},
        "client": _make_client(),
    }
    defaults.update(kwargs)

    lines: list[str] = []
    with (
        patch(
            "src.deletepy.operations.user_ops.user_output",
            side_effect=lambda msg, *a, **kw: lines.append(str(msg)),
        ),
    ):
        _print_user_operation_summary(**defaults)
    return "\n".join(lines)


def test_summary_reports_force_otp_failures():
    output = _summary_output(force_otp_failed=["auth0|1", "auth0|2"])

    assert "Force-OTP failures (2)" in output
    assert "auth0|1" in output
    assert "auth0|2" in output


def test_summary_reports_force_otp_orphans_distinctly():
    """Orphans read as 'flagged but NOT acted on', not as a flag failure."""
    output = _summary_output(force_otp_orphaned=["auth0|9"])

    assert "Force-OTP orphaned (1)" in output
    assert "auth0|9" in output
    assert "Force-OTP failures" not in output


def test_summary_omits_force_otp_sections_when_clean():
    output = _summary_output()

    assert "Force-OTP" not in output


def test_failed_users_reach_checkpoint_and_retry_file(tmp_path, monkeypatch):
    """A failed primary operation is recorded, not just counted as skipped.

    Failed users are marked processed, so resume cannot retry them.
    The checkpoint and the retry file are the only record of who failed.
    """
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    monkeypatch.chdir(tmp_path)
    client = _make_client()
    manager = CheckpointManager(checkpoint_dir=str(tmp_path / "checkpoints"))

    with (
        patch(
            "src.deletepy.operations.user_ops.delete_user",
            side_effect=lambda user_id, _client: user_id != "auth0|2",
        ),
        patch("src.deletepy.operations.user_ops._print_user_operation_summary"),
    ):
        batch_user_operations_with_checkpoints(
            user_ids=["auth0|1", "auth0|2", "auth0|3"],
            client=client,
            operation="delete",
            env="dev",
            checkpoint_manager=manager,
        )

    checkpoint_id = manager.list_checkpoints()[0].checkpoint_id
    checkpoint = manager.load_checkpoint(checkpoint_id)
    assert checkpoint.results.processed_count == 2
    assert checkpoint.results.skipped_count == 1
    assert checkpoint.results.failed_users == ["auth0|2"]

    retry_file = tmp_path / f"failed_delete_{checkpoint_id}.txt"
    assert retry_file.read_text() == "auth0|2\n"


def test_failed_users_record_resolved_id_not_email():
    """An email input is recorded as its resolved ID, not the email."""
    from src.deletepy.operations.user_ops import _process_user_batch

    client = _make_client()
    with (
        patch(
            "src.deletepy.operations.user_ops.get_user_id_from_email",
            return_value=["auth0|resolved"],
        ),
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(False, True),
        ),
    ):
        results = _process_user_batch(["user@example.com"], client, "block")

    assert results["failed_users"] == ["auth0|resolved"]
    assert results["skipped_count"] == 1


def test_report_failed_users_does_nothing_when_clean(tmp_path, monkeypatch):
    from src.deletepy.models.checkpoint import ProcessingResults
    from src.deletepy.operations.user_ops import _report_failed_users

    monkeypatch.chdir(tmp_path)
    with patch("src.deletepy.operations.user_ops.print_warning") as mock_warning:
        _report_failed_users(ProcessingResults(), "delete", "abc")

    mock_warning.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_report_failed_users_survives_unwritable_retry_file(tmp_path, monkeypatch):
    """The failed IDs are still printed if the retry file cannot be written."""
    from src.deletepy.core.exceptions import FileOperationError
    from src.deletepy.models.checkpoint import ProcessingResults
    from src.deletepy.operations.user_ops import _report_failed_users

    monkeypatch.chdir(tmp_path)
    lines: list[str] = []
    with (
        patch(
            "src.deletepy.operations.user_ops.safe_file_write",
            side_effect=FileOperationError("read-only"),
        ),
        patch(
            "src.deletepy.operations.user_ops.print_warning",
            side_effect=lambda msg, *a, **kw: lines.append(str(msg)),
        ),
        patch("src.deletepy.operations.user_ops.print_error") as mock_error,
    ):
        _report_failed_users(
            ProcessingResults(failed_users=["auth0|1"]), "block", "abc"
        )

    assert any("auth0|1" in line for line in lines)
    mock_error.assert_called_once()


def _failed_users_checkpoint(tmp_path, items):
    """Create a real block checkpoint saved under tmp_path."""
    from src.deletepy.models.checkpoint import OperationConfig, OperationType
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    manager = CheckpointManager(checkpoint_dir=str(tmp_path))
    checkpoint = manager.create_checkpoint(
        OperationType.BATCH_BLOCK, OperationConfig(environment="dev"), items
    )
    return manager, checkpoint


def test_process_and_update_batch_merges_failed_users_across_batches(tmp_path):
    """Failures from every batch end up in the saved checkpoint, in order."""
    from src.deletepy.operations.user_ops import (
        _initialize_batch_processing_state,
        _process_and_update_batch,
    )

    items = ["auth0|1", "auth0|2", "auth0|3", "auth0|4"]
    manager, checkpoint = _failed_users_checkpoint(tmp_path, items)
    tracking_state = _initialize_batch_processing_state()
    failing = {"auth0|2", "auth0|3"}

    with patch(
        "src.deletepy.operations.user_ops._block_user_steps",
        side_effect=lambda user_id, _client: (user_id not in failing, True),
    ):
        for batch in (items[:2], items[2:]):
            _process_and_update_batch(
                batch, checkpoint, manager, _make_client(), "block", tracking_state
            )

    saved = manager.load_checkpoint(checkpoint.checkpoint_id)
    assert saved.results.failed_users == ["auth0|2", "auth0|3"]
    assert saved.results.processed_count == 2
    assert saved.results.skipped_count == 2
    assert saved.remaining_items == []
    assert tracking_state["failed_users"] == ["auth0|2", "auth0|3"]


def test_checkpoint_details_lists_failed_users(tmp_path, capsys):
    """An interrupted run writes no retry file, so this view must show them."""
    manager, checkpoint = _failed_users_checkpoint(tmp_path, ["auth0|x"])
    checkpoint.results.failed_users = ["auth0|x"]

    manager.display_checkpoint_details(checkpoint)

    output = capsys.readouterr().out
    assert "Failed Users: 1" in output
    assert "    - auth0|x" in output


def test_checkpoint_details_omit_failed_users_when_clean(tmp_path, capsys):
    manager, checkpoint = _failed_users_checkpoint(tmp_path, ["auth0|x"])

    manager.display_checkpoint_details(checkpoint)

    assert "Failed Users" not in capsys.readouterr().out


def _send_ctrl_c() -> None:
    """Call the installed SIGINT handler as if the user pressed Ctrl-C."""
    import signal

    signal.getsignal(signal.SIGINT)(signal.SIGINT, None)


def test_ctrl_c_mid_batch_keeps_unreached_users_for_resume(tmp_path):
    """The first Ctrl-C finishes the current user and saves only reached users.

    Before, the handler was never installed, and when the flag did fire the
    whole batch was marked processed, so unreached users were lost.
    """
    from src.deletepy.models.checkpoint import CheckpointStatus
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    client = _make_client()
    manager = CheckpointManager(checkpoint_dir=str(tmp_path))
    blocked: list[str] = []

    def block_then_interrupt(user_id, _client):
        blocked.append(user_id)
        if user_id == "auth0|1":
            _send_ctrl_c()
        return True, True

    with (
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            side_effect=block_then_interrupt,
        ),
        patch("src.deletepy.operations.user_ops._print_user_operation_summary"),
    ):
        checkpoint_id = batch_user_operations_with_checkpoints(
            user_ids=["auth0|1", "auth0|2", "auth0|3"],
            client=client,
            operation="block",
            env="dev",
            checkpoint_manager=manager,
        )

    assert blocked == ["auth0|1"]
    assert checkpoint_id is not None
    checkpoint = manager.load_checkpoint(checkpoint_id)
    assert checkpoint.status == CheckpointStatus.CANCELLED
    assert checkpoint.processed_items == ["auth0|1"]
    assert checkpoint.remaining_items == ["auth0|2", "auth0|3"]
    assert checkpoint.results.processed_count == 1

    # Resume picks up exactly the unreached users.
    with (
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(True, True),
        ) as mock_block,
        patch("src.deletepy.operations.user_ops._print_user_operation_summary"),
    ):
        result = batch_user_operations_with_checkpoints(
            user_ids=checkpoint.remaining_items,
            client=client,
            operation="block",
            env="dev",
            resume_checkpoint_id=checkpoint_id,
            checkpoint_manager=manager,
        )

    assert result is None
    assert [c.args[0] for c in mock_block.call_args_list] == ["auth0|2", "auth0|3"]
    checkpoint = manager.load_checkpoint(checkpoint_id)
    assert checkpoint.status == CheckpointStatus.COMPLETED
    assert checkpoint.results.processed_count == 3


def test_ctrl_c_during_last_batch_is_not_finalized_as_completed(tmp_path):
    """A stop in the final batch must not reach _finalize_batch_processing."""
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    manager = CheckpointManager(checkpoint_dir=str(tmp_path))

    def interrupt(user_id, _client):
        _send_ctrl_c()
        return True, True

    with (
        patch(
            "src.deletepy.operations.user_ops._block_user_steps", side_effect=interrupt
        ),
        patch(
            "src.deletepy.operations.user_ops._finalize_batch_processing"
        ) as mock_finalize,
    ):
        checkpoint_id = batch_user_operations_with_checkpoints(
            user_ids=["auth0|1", "auth0|2"],
            client=_make_client(),
            operation="block",
            env="dev",
            checkpoint_manager=manager,
        )

    mock_finalize.assert_not_called()
    assert manager.load_checkpoint(checkpoint_id).remaining_items == ["auth0|2"]


def test_ctrl_c_during_last_user_still_finalizes(tmp_path, monkeypatch):
    """A stop that arrives during the final user leaves nothing to resume.

    The run must finish as COMPLETED and write the failed-users file. Before,
    it was marked CANCELLED with nothing left, so it could not be resumed and
    the failed users were never reported.
    """
    from src.deletepy.models.checkpoint import CheckpointStatus
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    monkeypatch.chdir(tmp_path)
    manager = CheckpointManager(checkpoint_dir=str(tmp_path / "checkpoints"))

    def fail_first_interrupt_last(user_id, _client):
        if user_id == "auth0|2":
            _send_ctrl_c()
        return user_id != "auth0|1", True

    with (
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            side_effect=fail_first_interrupt_last,
        ),
        patch("src.deletepy.operations.user_ops._print_user_operation_summary"),
    ):
        result = batch_user_operations_with_checkpoints(
            user_ids=["auth0|1", "auth0|2"],
            client=_make_client(),
            operation="block",
            env="dev",
            checkpoint_manager=manager,
        )

    assert result is None
    checkpoint_id = manager.list_checkpoints()[0].checkpoint_id
    checkpoint = manager.load_checkpoint(checkpoint_id)
    assert checkpoint.status == CheckpointStatus.COMPLETED
    assert checkpoint.remaining_items == []
    retry_file = tmp_path / f"failed_block_{checkpoint_id}.txt"
    assert retry_file.read_text() == "auth0|1\n"


def test_ctrl_c_marks_skipped_and_failed_users_as_handled(tmp_path):
    """Users that were reached but not processed must not be retried on resume.

    A failed operation, an email with no account and an invalid ID were all
    reached before the stop, so none of them may stay in remaining_items.
    """
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    manager = CheckpointManager(checkpoint_dir=str(tmp_path))
    reached = ["auth0|fail", "missing@example.com", "not-a-valid-id", "auth0|ok"]

    def block(user_id, _client):
        if user_id == "auth0|ok":
            _send_ctrl_c()
        return user_id != "auth0|fail", True

    with (
        patch("src.deletepy.operations.user_ops._block_user_steps", side_effect=block),
        patch(
            "src.deletepy.operations.user_ops.get_user_id_from_email",
            return_value=[],
        ),
    ):
        checkpoint_id = batch_user_operations_with_checkpoints(
            user_ids=[*reached, "auth0|unreached"],
            client=_make_client(),
            operation="block",
            env="dev",
            checkpoint_manager=manager,
        )

    checkpoint = manager.load_checkpoint(checkpoint_id)
    assert checkpoint.processed_items == reached
    assert checkpoint.remaining_items == ["auth0|unreached"]
    assert checkpoint.results.failed_users == ["auth0|fail"]
    assert checkpoint.results.not_found_users == ["missing@example.com"]
    assert checkpoint.results.invalid_user_ids == ["not-a-valid-id"]


def test_ctrl_c_during_summary_does_not_cancel_finished_run(tmp_path):
    """Signals during finalizing are deferred, so a finished run stays finished.

    Before, the summary ran inside graceful_shutdown(): a second Ctrl-C there
    raised KeyboardInterrupt and marked the run CANCELLED with nothing to resume.
    """
    import signal

    from src.deletepy.models.checkpoint import CheckpointStatus
    from src.deletepy.utils.checkpoint_manager import CheckpointManager

    manager = CheckpointManager(checkpoint_dir=str(tmp_path))

    def press_ctrl_c_twice(*_args):
        handler = signal.getsignal(signal.SIGINT)
        handler(signal.SIGINT, None)
        handler(signal.SIGINT, None)

    with (
        patch(
            "src.deletepy.operations.user_ops._block_user_steps",
            return_value=(True, True),
        ),
        patch(
            "src.deletepy.operations.user_ops._print_user_operation_summary",
            side_effect=press_ctrl_c_twice,
        ),
    ):
        result = batch_user_operations_with_checkpoints(
            user_ids=["auth0|1"],
            client=_make_client(),
            operation="block",
            env="dev",
            checkpoint_manager=manager,
        )

    assert result is None
    checkpoint = manager.list_checkpoints()[0]
    assert checkpoint.status == CheckpointStatus.COMPLETED


# ---------- sessions: paging and mixed results ----------


def test_revoke_user_sessions_follows_next_cursor():
    """Sessions past the first page are fetched and revoked too."""
    client = _make_client()
    client.get_user_sessions.side_effect = [
        APIResponse(
            success=True,
            status_code=200,
            data={"sessions": [{"id": "s1"}], "next": "cursor1"},
        ),
        APIResponse(success=True, status_code=200, data={"sessions": [{"id": "s2"}]}),
    ]
    client.delete_session.return_value = APIResponse(success=True, status_code=204)

    assert revoke_user_sessions("auth0|u", client) is True

    assert client.get_user_sessions.call_args_list == [
        call("auth0%7Cu"),
        call("auth0%7Cu", from_cursor="cursor1"),
    ]
    assert client.delete_session.call_args_list == [call("s1"), call("s2")]


def test_revoke_user_sessions_mixed_results_tries_all_and_fails():
    client = _make_client()
    client.get_user_sessions.return_value = APIResponse(
        success=True,
        status_code=200,
        data={"sessions": [{"id": "s1"}, {"id": "s2"}, {"id": "s3"}]},
    )
    client.delete_session.side_effect = [
        APIResponse(success=True, status_code=204),
        APIResponse(success=False, status_code=503, error_message="unavailable"),
        APIResponse(success=True, status_code=204),
    ]

    assert revoke_user_sessions("auth0|u", client) is False
    assert client.delete_session.call_count == 3


def test_revoke_grants_only_fails_when_a_session_delete_fails():
    client = _make_client()
    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": [{"id": "s1"}, {"id": "s2"}]}
    )
    client.delete_session.side_effect = [
        APIResponse(success=False, status_code=503, error_message="unavailable"),
        APIResponse(success=True, status_code=204),
    ]
    client.delete_user_grants.return_value = APIResponse(success=True, status_code=204)

    assert _execute_user_operation("revoke-grants-only", "auth0|u", client) is False
    assert client.delete_session.call_count == 2


# ---------- partial block ----------


def test_partially_blocked_user_is_reported_as_revocation_incomplete():
    """Blocked users are not failed or orphaned when only cleanup failed."""
    from src.deletepy.operations.user_ops import _process_user_batch

    client = _make_client()
    client.update_user.return_value = APIResponse(success=True, status_code=200)
    client.get_user_sessions.return_value = APIResponse(
        success=True, status_code=200, data={"sessions": []}
    )
    client.delete_user_grants.return_value = APIResponse(
        success=False, status_code=500, error_message="Server error"
    )
    client.block_user.return_value = APIResponse(success=True, status_code=200)

    results = _process_user_batch(
        ["auth0|u1"], client, "block", UserOperationOptions(force_otp=True)
    )

    assert results["processed_count"] == 1
    assert results["failed_users"] == []
    assert results["force_otp_orphaned"] == []
    assert results["revocation_incomplete"] == ["auth0|u1"]


def test_report_failed_users_adds_revocation_incomplete_to_retry_file(
    tmp_path, monkeypatch
):
    from src.deletepy.models.checkpoint import ProcessingResults
    from src.deletepy.operations.user_ops import _report_failed_users

    monkeypatch.chdir(tmp_path)
    lines: list[str] = []
    with patch(
        "src.deletepy.operations.user_ops.print_warning",
        side_effect=lambda msg, *a, **kw: lines.append(str(msg)),
    ):
        _report_failed_users(
            ProcessingResults(
                failed_users=["auth0|1"], revocation_incomplete=["auth0|2"]
            ),
            "block",
            "abc",
        )

    assert (tmp_path / "failed_block_abc.txt").read_text() == "auth0|1\nauth0|2\n"
    output = "\n".join(lines)
    assert "revocation incomplete (1)" in output.lower()
    assert "auth0|2" in output


# ---------- IDs that cannot be used ----------


def test_enterprise_id_with_at_sign_is_not_looked_up_as_email():
    from src.deletepy.operations.user_ops import _resolve_user_identifier_for_batch

    client = _make_client()
    results = {"not_found_users": [], "multiple_users": {}, "invalid_user_ids": []}

    resolved = _resolve_user_identifier_for_batch(
        "samlp|corp|john@example.com", client, results
    )

    assert resolved == "samlp|corp|john@example.com"
    client.get_users_by_email.assert_not_called()


def test_email_resolving_to_unusable_id_is_recorded_as_invalid():
    from src.deletepy.operations.user_ops import _resolve_user_identifier_for_batch

    client = _make_client()
    client.get_users_by_email.return_value = APIResponse(
        success=True, status_code=200, data=[{"user_id": "samlp|shib|abc/def="}]
    )
    results = {"invalid_user_ids": [], "failed_users": []}

    resolved = _resolve_user_identifier_for_batch("user@example.com", client, results)

    assert resolved is None
    assert results["invalid_user_ids"] == [
        "samlp|shib|abc/def= (resolved from user@example.com)"
    ]
    assert results["failed_users"] == ["user@example.com"]


def test_batch_continues_when_a_user_id_is_rejected():
    """A ValueError for one user is recorded; the rest of the batch still runs."""
    from src.deletepy.operations.user_ops import _process_user_batch

    client = _make_client()
    with patch(
        "src.deletepy.operations.user_ops._execute_user_operation",
        side_effect=[ValueError("bad id"), True],
    ):
        results = _process_user_batch(["auth0|1", "auth0|2"], client, "block")

    assert results["processed_count"] == 1
    assert results["skipped_count"] == 1
    assert results["invalid_user_ids"] == ["auth0|1 (bad id)"]
