"""Auth0-specific validation utilities.

This module is the single source of truth for Auth0 connection types and prefixes.
"""

# All known Auth0 connection types
AUTH0_CONNECTIONS = frozenset(
    {
        "auth0",
        "google-oauth2",
        "facebook",
        "github",
        "twitter",
        "linkedin",
        "apple",
        "microsoft",
        "windowslive",
        "line",
        "samlp",
        "oidc",
        "email",
    }
)

# Social/OAuth connection types
SOCIAL_CONNECTIONS = frozenset(
    {
        "google-oauth2",
        "facebook",
        "github",
        "twitter",
        "linkedin",
        "apple",
        "microsoft",
        "windowslive",
        "line",
    }
)

# Auth0 user ID prefixes (derived from connections)
AUTH0_USER_ID_PREFIXES = tuple(f"{conn}|" for conn in sorted(AUTH0_CONNECTIONS))


def is_auth0_user_id(identifier: str) -> bool:
    """Check if a string is an Auth0 user ID.

    Args:
        identifier: String to check

    Returns:
        True if the string starts with a known Auth0 user ID prefix
    """
    return identifier.startswith(AUTH0_USER_ID_PREFIXES)


def looks_like_email(identifier: str) -> bool:
    """Check if an input value should be treated as an email address.

    User IDs can contain an @ sign too, as in "samlp|my-connection|john@example.com".
    A value with a pipe is always treated as a user ID.

    Args:
        identifier: Input value to check

    Returns:
        True if the value contains an @ sign and no pipe
    """
    return "@" in identifier and "|" not in identifier


def validate_auth0_user_id(user_id: str) -> bool:
    """Validate Auth0 user ID format.

    Auth0 user IDs are "provider|identifier", for example:
    - auth0|123456789012345678901234
    - google-oauth2|123456789012345678901
    - apple|001234.0a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d.1234
    - samlp|my-connection|john@example.com (enterprise IDs add a connection)

    Args:
        user_id: The user ID to validate

    Returns:
        bool: True if valid Auth0 user ID format, False otherwise
    """
    # Import here to avoid circular imports
    from .validators import InputValidator

    result = InputValidator.validate_auth0_user_id_enhanced(user_id)
    return result.is_valid


def parse_auth0_user_id(user_id: str) -> tuple[str, str]:
    """Split an Auth0 user ID at the first pipe into provider and identifier.

    The identifier can contain more pipes, as in "my-connection|id" for
    enterprise logins.

    Args:
        user_id: Auth0 user ID to parse

    Returns:
        Tuple of (provider, identifier)

    Raises:
        ValueError: If user_id is not a valid Auth0 user ID format
    """
    if not validate_auth0_user_id(user_id):
        raise ValueError(f"Invalid Auth0 user ID format: {user_id}")

    connection, identifier = user_id.split("|", 1)
    return connection, identifier


def get_connection_type(user_id: str) -> str:
    """Extract connection type from Auth0 user ID.

    Args:
        user_id: Auth0 user ID

    Returns:
        Connection type (e.g., 'auth0', 'google-oauth2', 'facebook')

    Raises:
        ValueError: If user_id is not a valid Auth0 user ID format
    """
    connection, _ = parse_auth0_user_id(user_id)
    return connection


def is_social_connection(user_id: str) -> bool:
    """Check if user ID belongs to a social connection.

    Args:
        user_id: Auth0 user ID

    Returns:
        True if it's a social connection, False otherwise
    """
    try:
        connection = get_connection_type(user_id)
        return connection in SOCIAL_CONNECTIONS
    except ValueError:
        return False


def is_database_connection(user_id: str) -> bool:
    """Check if user ID belongs to a database connection.

    Args:
        user_id: Auth0 user ID

    Returns:
        True if it's a database connection, False otherwise
    """
    try:
        connection = get_connection_type(user_id)
        return connection == "auth0"
    except ValueError:
        return False
