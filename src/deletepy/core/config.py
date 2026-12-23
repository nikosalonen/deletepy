"""Configuration utilities for Auth0 API access."""

import os
from typing import Any, cast

import dotenv

from .exceptions import AuthConfigError

# Global constants for API configuration
API_RATE_LIMIT = 0.5  # seconds between requests
API_CONNECT_TIMEOUT = 5  # connection timeout in seconds
API_READ_TIMEOUT = 15  # read timeout in seconds
API_TIMEOUT = (API_CONNECT_TIMEOUT, API_READ_TIMEOUT)  # combined timeout tuple
API_MAX_RETRIES = 3  # max retries for timeout/connection errors
API_RETRY_BACKOFF_BASE = 1.0  # base delay in seconds for exponential backoff


def check_env_file() -> None:
    """Load the .env file, if there is one.

    Uses .env in the current folder, or else the closest one above the package
    (a source checkout). Values in the file win over exported variables. This
    is the only place that loads .env, so the tenant shown in a prompt is
    always the tenant the run uses.
    """
    env_path = ".env" if os.path.exists(".env") else dotenv.find_dotenv()
    if env_path:
        dotenv.load_dotenv(env_path, override=True)


def validate_env_var(name: str, value: str | None) -> str:
    """Validate that an environment variable is set and not empty.

    Args:
        name: Environment variable name
        value: Environment variable value

    Returns:
        str: The validated value

    Raises:
        AuthConfigError: If the environment variable is missing or empty
    """
    from ..utils.validators import SecurityValidator

    if not value:
        raise AuthConfigError(
            f"Environment variable {name} is required but not set or empty"
        )

    # Sanitize the environment variable value
    sanitized_value = SecurityValidator.sanitize_user_input(value)
    if not sanitized_value:
        raise AuthConfigError(
            f"Environment variable {name} contains invalid characters"
        )

    return sanitized_value


def get_env_config(env: str = "dev") -> dict[str, Any]:
    """Get Auth0 configuration from environment variables.

    Args:
        env: Environment to get config for ('dev' or 'prod')

    Returns:
        Dict[str, Any]: Configuration dictionary

    Raises:
        AuthConfigError: If required environment variables are missing
    """
    check_env_file()

    # Determine prefix based on environment
    prefix = "DEV_" if env == "dev" else ""

    # Get required environment variables
    domain = validate_env_var(
        f"{prefix}AUTH0_DOMAIN", os.getenv(f"{prefix}AUTH0_DOMAIN")
    )
    client_id = validate_env_var(
        f"{prefix}AUTH0_CLIENT_ID", os.getenv(f"{prefix}AUTH0_CLIENT_ID")
    )
    client_secret = validate_env_var(
        f"{prefix}AUTH0_CLIENT_SECRET", os.getenv(f"{prefix}AUTH0_CLIENT_SECRET")
    )

    # Validate domain format
    if not domain.endswith(".auth0.com") and not domain.endswith(".eu.auth0.com"):
        raise AuthConfigError(
            f"Invalid Auth0 domain format: {domain}. "
            "Domain should end with .auth0.com or .eu.auth0.com"
        )

    # Validate client_id format (basic check)
    if len(client_id) < 10:
        raise AuthConfigError(f"Invalid Auth0 client ID format: {client_id}")

    return {
        "domain": domain,
        "client_id": client_id,
        "client_secret": client_secret,
        "environment": env,
        "base_url": f"https://{domain}",
    }


def get_base_url(env: str = "dev") -> str:
    """Get the Auth0 base URL for the given environment."""
    config = get_env_config(env)
    return cast(str, config["base_url"])


def validate_rate_limit_config() -> None:
    """Validate that rate limiting configuration is safe for Auth0 API.

    Auth0 has rate limits of approximately 2 requests per second for Management API.
    This function ensures our configuration respects these limits.

    Raises:
        AuthConfigError: If rate limiting configuration is unsafe
    """
    if API_RATE_LIMIT < 0.5:
        raise AuthConfigError(
            f"API_RATE_LIMIT ({API_RATE_LIMIT}) is too aggressive. "
            "Auth0 Management API allows max 2 requests/second. "
            "Use at least 0.5 seconds between requests."
        )
