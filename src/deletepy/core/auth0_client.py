"""Unified Auth0 API client for centralized HTTP operations."""

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Any

import requests

from .config import API_MAX_RETRIES, API_RATE_LIMIT, API_RETRY_BACKOFF_BASE, API_TIMEOUT
from .exceptions import Auth0ManagerError, AuthenticationError


class HttpMethod(Enum):
    """HTTP methods supported by the Auth0 client."""

    GET = "GET"
    POST = "POST"
    PATCH = "PATCH"
    DELETE = "DELETE"
    PUT = "PUT"


# Methods safe to retry on 5xx without risking duplicated side effects.
_IDEMPOTENT_METHODS = {HttpMethod.GET, HttpMethod.PUT, HttpMethod.DELETE}

# Largest page the user sessions endpoint allows
SESSIONS_PAGE_SIZE = 100


@dataclass
class APIResponse:
    """Standardized API response wrapper.

    Attributes:
        success: Whether the request was successful
        status_code: HTTP status code
        data: Response data (parsed JSON or None)
        error_message: Error message if request failed
        rate_limit_remaining: Remaining rate limit from response headers
        rate_limit_reset: Rate limit reset time from response headers
    """

    success: bool
    status_code: int
    data: dict[str, Any] | list[Any] | None = None
    error_message: str | None = None
    rate_limit_remaining: int | None = None
    rate_limit_reset: int | None = None


@dataclass
class Auth0Context:
    """Context object for Auth0 API operations.

    Encapsulates authentication and environment information needed
    for API requests.

    Attributes:
        token: Auth0 access token
        base_url: Auth0 API base URL (e.g., https://your-tenant.auth0.com)
        env: Environment name (dev/prod)
    """

    token: str
    base_url: str
    env: str = "dev"

    @property
    def domain(self) -> str:
        """Auth0 domain without the scheme, e.g. "your-tenant.auth0.com"."""
        return self.base_url.removeprefix("https://")


class Auth0Client:
    """Unified client for Auth0 Management API operations.

    This client provides:
    - Automatic header construction
    - Consistent rate limiting
    - Centralized error handling
    - Response parsing and wrapping
    - Dynamic rate limit adaptation based on response headers
    """

    USER_AGENT = "DeletePy/1.0 (Auth0 User Management Tool)"

    def __init__(
        self,
        context: Auth0Context,
        rate_limit: float = API_RATE_LIMIT,
        timeout: tuple[int, int] | int = API_TIMEOUT,
        max_retries: int = API_MAX_RETRIES,
        retry_backoff_base: float = API_RETRY_BACKOFF_BASE,
        token_provider: Callable[[], str] | None = None,
    ):
        """Initialize the Auth0 client.

        Args:
            context: Auth0 context with authentication information
            rate_limit: Minimum time between requests in seconds
            timeout: Request timeout as (connect, read) tuple or single value in seconds
            max_retries: Maximum number of retries for timeout/connection errors
            retry_backoff_base: Base delay in seconds for exponential backoff
            token_provider: Fetches a new access token when the current one is
                refused, for example because it expired during a long run
        """
        self.context = context
        self.rate_limit = rate_limit
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff_base = retry_backoff_base
        self.token_provider = token_provider
        self._last_request_time: float = 0

    @property
    def token(self) -> str:
        """Get the current access token."""
        return self.context.token

    @property
    def base_url(self) -> str:
        """Get the base URL."""
        return self.context.base_url

    def _build_headers(
        self, extra_headers: dict[str, str] | None = None
    ) -> dict[str, str]:
        """Build HTTP headers for Auth0 API requests.

        Args:
            extra_headers: Additional headers to include

        Returns:
            dict: Complete headers dictionary
        """
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
            "User-Agent": self.USER_AGENT,
        }
        if extra_headers:
            headers.update(extra_headers)
        return headers

    def _apply_rate_limit(self, response: requests.Response | None = None) -> None:
        """Apply rate limiting between requests.

        If response headers indicate low remaining rate limit,
        adaptively wait longer.

        Args:
            response: Optional response to check for rate limit headers
        """
        sleep_time = self.rate_limit

        if response is not None:
            # Parse rate limit headers for adaptive throttling
            remaining = response.headers.get("X-RateLimit-Remaining")
            reset_time = response.headers.get("X-RateLimit-Reset")

            if remaining is not None:
                try:
                    remaining_int = int(remaining)
                    # If we're running low on rate limit, wait longer
                    if remaining_int < 5 and reset_time is not None:
                        reset_int = int(reset_time)
                        current_time = int(time.time())
                        if reset_int > current_time:
                            # Wait until reset, with a small buffer
                            sleep_time = max(sleep_time, reset_int - current_time + 0.5)
                except (ValueError, TypeError):
                    pass

        time.sleep(sleep_time)

    def _parse_rate_limit_headers(
        self, response: requests.Response
    ) -> tuple[int | None, int | None]:
        """Parse rate limit information from response headers.

        Args:
            response: HTTP response

        Returns:
            tuple: (remaining, reset_time)
        """
        remaining = None
        reset_time = None

        try:
            if "X-RateLimit-Remaining" in response.headers:
                remaining = int(response.headers["X-RateLimit-Remaining"])
            if "X-RateLimit-Reset" in response.headers:
                reset_time = int(response.headers["X-RateLimit-Reset"])
        except (ValueError, TypeError):
            pass

        return remaining, reset_time

    def _compute_retry_delay(self, response: requests.Response, attempt: int) -> float:
        """Compute how long to sleep before retrying a 429/5xx response.

        Prefers the HTTP-standard ``Retry-After`` header, then
        ``X-RateLimit-Reset`` (absolute epoch seconds), and finally falls back
        to exponential backoff. A small jitter is added to reduce thundering
        herd on parallel clients.

        Args:
            response: The HTTP response that triggered the retry.
            attempt: Zero-based retry attempt number.

        Returns:
            Seconds to sleep (always >= 0).
        """
        delay: float | None = None

        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                delay = float(retry_after)
            except ValueError:
                try:
                    parsed_dt = parsedate_to_datetime(retry_after)
                except (TypeError, ValueError):
                    parsed_dt = None
                if parsed_dt is not None:
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=UTC)
                    seconds = (parsed_dt - datetime.now(UTC)).total_seconds()
                    delay = max(0.0, seconds) if seconds > 0 else None
                else:
                    delay = None

        if delay is None:
            _, reset_time = self._parse_rate_limit_headers(response)
            if reset_time is not None:
                delay = max(0.0, reset_time - time.time())

        if delay is None:
            delay = self.retry_backoff_base * (2**attempt)

        return max(0.0, delay) + random.uniform(0, 0.5)

    def _handle_response(
        self,
        response: requests.Response,
        operation_name: str = "API request",
    ) -> APIResponse:
        """Handle HTTP response and create standardized APIResponse.

        Args:
            response: HTTP response from requests
            operation_name: Name of the operation for error messages

        Returns:
            APIResponse: Standardized response wrapper
        """
        remaining, reset_time = self._parse_rate_limit_headers(response)

        # Handle rate limiting
        if response.status_code == 429:
            return APIResponse(
                success=False,
                status_code=429,
                error_message=f"Rate limit exceeded during {operation_name}",
                rate_limit_remaining=remaining,
                rate_limit_reset=reset_time,
            )

        # Handle not found
        if response.status_code == 404:
            return APIResponse(
                success=False,
                status_code=404,
                error_message=f"Resource not found during {operation_name}",
                rate_limit_remaining=remaining,
                rate_limit_reset=reset_time,
            )

        # Handle other client errors
        if 400 <= response.status_code < 500:
            try:
                error_data = response.json()
                if isinstance(error_data, dict):
                    error_msg = error_data.get(
                        "message", error_data.get("error", str(error_data))
                    )
                else:
                    # Handle non-dict JSON responses (list, string, etc.)
                    error_msg = str(error_data)
            except ValueError:
                error_msg = response.text or f"Client error {response.status_code}"

            return APIResponse(
                success=False,
                status_code=response.status_code,
                error_message=f"{operation_name} failed: {error_msg}",
                rate_limit_remaining=remaining,
                rate_limit_reset=reset_time,
            )

        # Handle server errors
        if response.status_code >= 500:
            return APIResponse(
                success=False,
                status_code=response.status_code,
                error_message=f"Server error during {operation_name}: {response.status_code}",
                rate_limit_remaining=remaining,
                rate_limit_reset=reset_time,
            )

        # Success - parse response body
        data = None
        if response.text:
            try:
                data = response.json()
            except ValueError:
                # Response might not be JSON (e.g., 204 No Content)
                pass

        return APIResponse(
            success=True,
            status_code=response.status_code,
            data=data,
            rate_limit_remaining=remaining,
            rate_limit_reset=reset_time,
        )

    def request(
        self,
        method: HttpMethod,
        endpoint: str,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        operation_name: str = "API request",
    ) -> APIResponse:
        """Make an HTTP request to the Auth0 API.

        Args:
            method: HTTP method to use
            endpoint: API endpoint (relative to base_url, e.g., "/api/v2/users")
            params: Query parameters
            json_data: JSON body data
            extra_headers: Additional headers
            operation_name: Name of the operation for error messages

        Returns:
            APIResponse: Standardized response wrapper

        Raises:
            AuthenticationError: If Auth0 refuses the token (401) and a new
                token does not help
        """
        response = self._send(
            method, endpoint, params, json_data, extra_headers, operation_name
        )
        if response.status_code == 401 and self._renew_token():
            response = self._send(
                method, endpoint, params, json_data, extra_headers, operation_name
            )
        if response.status_code == 401:
            raise AuthenticationError(
                "Auth0 refused the access token", response.error_message
            )
        return response

    def _renew_token(self) -> bool:
        """Fetch a new access token. Returns False if there is no way to."""
        if self.token_provider is None:
            return False
        try:
            self.context.token = self.token_provider()
        except (Auth0ManagerError, requests.exceptions.RequestException) as e:
            raise AuthenticationError("Could not renew the access token", str(e)) from e
        return True

    def _send(
        self,
        method: HttpMethod,
        endpoint: str,
        params: dict[str, Any] | None,
        json_data: dict[str, Any] | None,
        extra_headers: dict[str, str] | None,
        operation_name: str,
    ) -> APIResponse:
        """Send one request with the current token, retrying temporary errors."""
        url = f"{self.base_url}{endpoint}"
        headers = self._build_headers(extra_headers)

        last_error: str = ""
        last_api_response: APIResponse | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = requests.request(
                    method=method.value,
                    url=url,
                    headers=headers,
                    params=params,
                    json=json_data,
                    timeout=self.timeout,
                )

                api_response = self._handle_response(response, operation_name)

                # Retry on 429 always; retry 5xx only for idempotent methods
                # so that non-idempotent calls (POST/PATCH) are not silently
                # duplicated on server errors.
                should_retry = api_response.status_code == 429 or (
                    api_response.status_code >= 500 and method in _IDEMPOTENT_METHODS
                )
                if should_retry and attempt < self.max_retries:
                    # Retry-After / X-RateLimit-Reset already accounts for
                    # server-side throttling; skip _apply_rate_limit here to
                    # avoid double-sleeping before the backoff.
                    time.sleep(self._compute_retry_delay(response, attempt))
                    last_api_response = api_response
                    continue

                # Throttle the next caller before returning.
                self._apply_rate_limit(response)
                return api_response

            except requests.exceptions.Timeout:
                last_error = f"Request timeout during {operation_name}"
                last_api_response = None
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_base * (2**attempt))
                    continue
            except requests.exceptions.ConnectionError:
                last_error = f"Connection error during {operation_name}"
                last_api_response = None
                if attempt < self.max_retries:
                    time.sleep(self.retry_backoff_base * (2**attempt))
                    continue
            except requests.exceptions.RequestException as e:
                return APIResponse(
                    success=False,
                    status_code=0,
                    error_message=f"Request failed during {operation_name}: {str(e)}",
                )

        if last_api_response is not None:
            return last_api_response

        return APIResponse(
            success=False,
            status_code=0,
            error_message=f"{last_error} (after {self.max_retries + 1} attempts)",
        )

    def get(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        operation_name: str = "GET request",
    ) -> APIResponse:
        """Make a GET request to the Auth0 API.

        Args:
            endpoint: API endpoint
            params: Query parameters
            operation_name: Name of the operation

        Returns:
            APIResponse: Standardized response wrapper
        """
        return self.request(
            method=HttpMethod.GET,
            endpoint=endpoint,
            params=params,
            operation_name=operation_name,
        )

    def post(
        self,
        endpoint: str,
        json_data: dict[str, Any] | None = None,
        operation_name: str = "POST request",
    ) -> APIResponse:
        """Make a POST request to the Auth0 API.

        Args:
            endpoint: API endpoint
            json_data: JSON body data
            operation_name: Name of the operation

        Returns:
            APIResponse: Standardized response wrapper
        """
        return self.request(
            method=HttpMethod.POST,
            endpoint=endpoint,
            json_data=json_data,
            operation_name=operation_name,
        )

    def patch(
        self,
        endpoint: str,
        json_data: dict[str, Any] | None = None,
        operation_name: str = "PATCH request",
    ) -> APIResponse:
        """Make a PATCH request to the Auth0 API.

        Args:
            endpoint: API endpoint
            json_data: JSON body data
            operation_name: Name of the operation

        Returns:
            APIResponse: Standardized response wrapper
        """
        return self.request(
            method=HttpMethod.PATCH,
            endpoint=endpoint,
            json_data=json_data,
            operation_name=operation_name,
        )

    def delete(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        operation_name: str = "DELETE request",
    ) -> APIResponse:
        """Make a DELETE request to the Auth0 API.

        Args:
            endpoint: API endpoint
            params: Query parameters
            operation_name: Name of the operation

        Returns:
            APIResponse: Standardized response wrapper
        """
        return self.request(
            method=HttpMethod.DELETE,
            endpoint=endpoint,
            params=params,
            operation_name=operation_name,
        )

    # Convenience methods for common Auth0 operations

    def get_user(self, user_id: str) -> APIResponse:
        """Get user details by ID.

        Args:
            user_id: URL-encoded Auth0 user ID

        Returns:
            APIResponse: Response containing user data
        """
        return self.get(
            endpoint=f"/api/v2/users/{user_id}",
            operation_name="get user",
        )

    def get_users_by_email(self, email: str) -> APIResponse:
        """Get users by email address.

        Args:
            email: Email address to search for

        Returns:
            APIResponse: Response containing list of users
        """
        return self.get(
            endpoint="/api/v2/users-by-email",
            params={"email": email},
            operation_name="get users by email",
        )

    def delete_user(self, user_id: str) -> APIResponse:
        """Delete a user.

        Args:
            user_id: URL-encoded Auth0 user ID

        Returns:
            APIResponse: Response indicating success/failure
        """
        return self.delete(
            endpoint=f"/api/v2/users/{user_id}",
            operation_name="delete user",
        )

    def update_user(self, user_id: str, data: dict[str, Any]) -> APIResponse:
        """Update user properties.

        Args:
            user_id: URL-encoded Auth0 user ID
            data: Properties to update

        Returns:
            APIResponse: Response containing updated user data
        """
        return self.patch(
            endpoint=f"/api/v2/users/{user_id}",
            json_data=data,
            operation_name="update user",
        )

    def block_user(self, user_id: str) -> APIResponse:
        """Block a user.

        Args:
            user_id: URL-encoded Auth0 user ID

        Returns:
            APIResponse: Response indicating success/failure
        """
        return self.update_user(user_id, {"blocked": True})

    def get_user_sessions(
        self, user_id: str, from_cursor: str | None = None
    ) -> APIResponse:
        """Get one page of active sessions for a user.

        Args:
            user_id: URL-encoded Auth0 user ID
            from_cursor: The "next" value from the previous page, if any

        Returns:
            APIResponse: Data has "sessions" and, if more pages exist, "next"
        """
        params: dict[str, Any] = {"take": SESSIONS_PAGE_SIZE}
        if from_cursor:
            params["from"] = from_cursor
        return self.get(
            endpoint=f"/api/v2/users/{user_id}/sessions",
            params=params,
            operation_name="get user sessions",
        )

    def delete_session(self, session_id: str) -> APIResponse:
        """Delete a specific session.

        Args:
            session_id: Session ID to delete

        Returns:
            APIResponse: Response indicating success/failure
        """
        return self.delete(
            endpoint=f"/api/v2/sessions/{session_id}",
            operation_name="delete session",
        )

    def delete_user_grants(self, user_id: str) -> APIResponse:
        """Delete all grants for a user.

        Args:
            user_id: Raw Auth0 user ID (not URL-encoded, passed as query param)

        Returns:
            APIResponse: Response indicating success/failure
        """
        return self.delete(
            endpoint="/api/v2/grants",
            params={"user_id": user_id},
            operation_name="delete user grants",
        )

    def unlink_identity(
        self,
        user_id: str,
        provider: str,
        identity_id: str,
    ) -> APIResponse:
        """Unlink a secondary identity from a user.

        Args:
            user_id: URL-encoded Auth0 user ID
            provider: Identity provider (e.g., "google-oauth2")
            identity_id: Identity ID to unlink

        Returns:
            APIResponse: Response indicating success/failure
        """
        return self.delete(
            endpoint=f"/api/v2/users/{user_id}/identities/{provider}/{identity_id}",
            operation_name="unlink identity",
        )

    def search_users(
        self,
        query: str,
        page: int = 0,
        per_page: int = 100,
        include_totals: bool = True,
    ) -> APIResponse:
        """Search for users using a query string.

        Args:
            query: Lucene query string
            page: Page number (0-based)
            per_page: Results per page
            include_totals: Whether to include total count

        Returns:
            APIResponse: Response containing search results
        """
        return self.get(
            endpoint="/api/v2/users",
            params={
                "q": query,
                "search_engine": "v3",
                "page": str(page),
                "per_page": str(per_page),
                "include_totals": str(include_totals).lower(),
            },
            operation_name="search users",
        )


def create_client_from_token(
    token: str,
    base_url: str,
    env: str = "dev",
    token_provider: Callable[[], str] | None = None,
) -> Auth0Client:
    """Factory function to create an Auth0Client from basic parameters.

    Args:
        token: Auth0 access token
        base_url: Auth0 API base URL
        env: Environment name
        token_provider: Fetches a new token when the current one is refused

    Returns:
        Auth0Client: Configured client instance
    """
    context = Auth0Context(token=token, base_url=base_url, env=env)
    return Auth0Client(context, token_provider=token_provider)
