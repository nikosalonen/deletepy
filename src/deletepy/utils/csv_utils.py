"""CSV processing utilities for Auth0 user management."""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from functools import cache
from typing import Any, NamedTuple, TextIO

from ..core.auth import get_access_token
from ..core.auth0_client import Auth0Client, create_client_from_token
from ..core.config import get_base_url
from ..core.exceptions import (
    AuthenticationError,
    FileOperationError,
    UserLookupError,
)
from ..operations.user_ops import get_user_details, get_users_by_email
from ..utils.display_utils import (
    choose_option,
    print_error,
    print_info,
    print_warning,
)
from .auth_utils import looks_like_email
from .file_utils import safe_file_read, safe_file_write
from .logging_utils import user_output
from .validators import SecurityValidator

# Column names that mark a one-column file as CSV, without case or punctuation
_KNOWN_HEADERS = frozenset(
    {
        *("id", "ids", "userid", "userids", "identifier", "identifiers"),
        *("user", "users", "username", "usernames", "name", "nickname"),
        *("email", "emails", "emailaddress", "mail", "subject", "sub", "principal"),
    }
)


def _is_user_id(identifier: str) -> bool:
    """Tell a user ID from an email or username, whatever the provider.

    Only user IDs contain a pipe. A list of known providers would miss custom
    and enterprise connections such as "oauth2|my__conn|42".
    """
    return "|" in identifier


@cache
def _client_for_env(env: str) -> Auth0Client:
    """Create one client per environment, so all rows share one token."""
    return create_client_from_token(
        get_access_token(env),
        get_base_url(env),
        env,
        token_provider=lambda: get_access_token(env),
    )


def sanitize_identifiers(identifiers: list[str]) -> list[str]:
    """Sanitize identifiers by redacting sensitive data.

    Args:
        identifiers: List of identifiers to sanitize.

    Returns:
        List of sanitized identifiers.
    """
    redacted_keywords = ["client_secret", "auth0"]
    return [
        (
            identifier
            if not any(keyword in identifier.lower() for keyword in redacted_keywords)
            else "[REDACTED]"
        )
        for identifier in identifiers
    ]


class CleanupResult(NamedTuple):
    """Identifiers read from a file, and those that could not be converted.

    An unresolved identifier is also in identifiers, in its original form. A
    row without an identifier is only in unresolved, as in "line 3".
    """

    identifiers: list[str]
    unresolved: list[str]


class CsvRowData(NamedTuple):
    """Data structure to hold CSV row information for enhanced processing."""

    identifier: str
    user_id: str | None
    row_data: dict[str, str]


class FileContent(NamedTuple):
    """What was read from an input file, before any lookup."""

    identifiers: list[str | CsvRowData]
    # True if the values are used as they are, whatever they look like
    keep_as_is: bool = False
    # Rows that have data but no identifier, as in "line 3"
    rows_without_value: Sequence[str] = ()


def find_best_column(headers: list[str], output_type: str = "user_id") -> str | None:
    """Find the most likely column containing user identifiers or requested output type.

    Args:
        headers: List of CSV column headers
        output_type: Type of output desired (username|email|user_id)

    Returns:
        Best matching column name or None if no match found
    """
    # First check for exact match based on output type
    if output_type == "email":
        for header in headers:
            if header.lower() in ["email", "email_address", "mail"]:
                return header
    elif output_type == "username":
        for header in headers:
            if header.lower() in ["username", "user_name", "name", "nickname"]:
                return header
    elif output_type == "user_id":
        for header in headers:
            if header.lower() == "user_id":
                return header

    # Then use fuzzy matching patterns based on output type
    if output_type == "email":
        # For email output, prefer user_name column since it often contains email-like data
        patterns = [r"user.*name", r"username", r"email", r"mail"]
    elif output_type == "username":
        patterns = [r"user.*name", r"username", r"name", r"nickname"]
    else:  # user_id or fallback
        patterns = [
            r"user.*id",
            r"user.*name",
            r"username",
            r"userid",
            r"email",
            r"identifier",
            r"subject",
            r"principal",
            r"detail\.data\.user",  # More specific: detail.data.user_name, detail.data.user_id
        ]

    for pattern in patterns:
        for header in headers:
            # Skip columns that are clearly not user identifiers
            if re.search(
                r"ip|address|location|geo|timestamp|time|date", header.lower()
            ):
                continue
            if re.search(pattern, header.lower()):
                return header

    return None


def resolve_encoded_username(username: str, env: str | None = None) -> str:
    """Resolve encoded username to actual email using Auth0 API.

    Note: Auth0 usernames cannot contain '@' - if there's an '@' it's already an email.
    Only encoded usernames with '_at_' or '__' patterns need resolution.

    Args:
        username: Encoded username (with _at_ or __) or regular identifier
        env: Environment to use for Auth0 API (dev/prod). Without one, the @
            is put back without checking who the address belongs to.

    Returns:
        Resolved email address or original identifier if resolution fails
    """
    validated_username = _validate_username_input(username)
    if not validated_username:
        return ""

    if not _needs_username_resolution(validated_username):
        return validated_username

    if env:
        return _look_up_encoded_username(validated_username, env)
    return _decode_username(validated_username)


def _validate_username_input(username: str) -> str:
    """Validate and clean username input with comprehensive validation.

    Args:
        username: Raw username input

    Returns:
        Cleaned username or empty string if invalid
    """
    if not username:
        return ""

    # Sanitize the input first
    sanitized = SecurityValidator.sanitize_user_input(username)
    return sanitized if sanitized else ""


def _needs_username_resolution(username: str) -> bool:
    """Check if username needs resolution to email.

    Args:
        username: Cleaned username

    Returns:
        True if resolution is needed, False if already resolved
    """
    # If it contains '@', it's already an email address (Auth0 usernames cannot have '@')
    if "@" in username:
        return False

    # If it's an Auth0 ID format, return as-is
    if _is_user_id(username):
        return False

    # Only try to resolve if it contains encoded patterns
    return _is_encoded(username)


def _is_encoded(username: str) -> bool:
    """Check if a username may be an email with its @ replaced."""
    return "_at_" in username or "__" in username


def _look_up_encoded_username(username: str, env: str) -> str:
    """Find the email of an encoded username in Auth0.

    Args:
        username: Encoded username to resolve
        env: Environment for Auth0 API

    Returns:
        The user's email, or the username unchanged if it is unknown
    """
    try:
        user_details = _search_user_by_field(username, _client_for_env(env))
    except UserLookupError as e:
        print_warning(f"Could not look up {username}, so it is unchanged: {e}")
        return username
    email = (user_details or {}).get("email")
    return email if email and isinstance(email, str) else username


def _decode_username(username: str) -> str:
    """Put the @ back into an encoded username.

    This is a guess. The username can belong to a user with another email, and
    the decoded address to someone else, so never use it with an environment.
    """
    return username.replace("_at_" if "_at_" in username else "__", "@")


def clean_identifier(
    value: str, env: str | None = None, preserve_encoded: bool = False
) -> str:
    """Clean and normalize user identifiers with comprehensive validation.

    Args:
        value: Raw identifier value
        env: Environment to use for Auth0 API resolution (optional)
        preserve_encoded: If True, keep encoded usernames as-is instead of resolving

    Returns:
        Cleaned identifier
    """
    if not value:
        return ""

    # Sanitize the input first
    value = SecurityValidator.sanitize_user_input(value)
    if not value:
        return ""

    # A user ID can contain the same patterns as an encoded username
    if _is_user_id(value):
        return value

    # Handle encoded usernames with Auth0 API resolution
    if _is_encoded(value):
        if preserve_encoded:
            # Keep encoded usernames as-is
            return value
        return resolve_encoded_username(value, env)

    return value


def _column_name(header: str) -> str:
    """Reduce a header to its lower case letters, e.g. "User ID" to "userid".

    Auth0 log exports use paths such as "detail.data.user_id", where the last
    part is the column name.
    """
    name = header.strip().strip("\"'").lower()
    if name.startswith(("detail.", "data.")):
        name = name.rsplit(".", 1)[1]
    return re.sub(r"[^a-z]", "", name)


def _is_known_header(cell: str) -> bool:
    """Check if a cell of the first line is a known column name."""
    return _column_name(cell) in _KNOWN_HEADERS and not re.search(r"\d", cell)


def _split_cells(line: str) -> list[str]:
    """Split one line of a CSV file or a list into its cells."""
    return [cell.strip() for cell in next(csv.reader([line.strip()]), [])]


def _detect_file_type(first_line: str) -> str:
    """Detect whether a file is a list of users or a CSV file with a header.

    Treating a user as the header would silently drop that user, so a line is
    only a header if nothing in it looks like one.

    Args:
        first_line: First line of the file

    Returns:
        'plain_text' or 'csv'
    """
    cells = _split_cells(first_line)
    if not cells or any(_is_user_id(c) or looks_like_email(c) for c in cells):
        return "plain_text"
    if any(_is_known_header(cell) for cell in cells):
        return "csv"
    first_cell = cells[0]
    if len(cells) == 1 or first_cell.isdigit() or _is_encoded(first_cell):
        return "plain_text"
    return "csv"


def _pick_column(rows: list[list[str]], output_type: str) -> int:
    """Pick the column that identifies the users in a list without a header.

    It is the first one with a user ID or an email, or else the first column.
    The whole list uses the same column, because another cell of a line can be
    somebody else, such as the user's manager.
    """
    checks = [_is_user_id, looks_like_email]
    if output_type == "email":
        checks.reverse()
    for check in checks:
        matches = [i for cells in rows for i, cell in enumerate(cells) if check(cell)]
        if matches:
            return min(matches)
    return 0


def _process_plain_text(infile: TextIO, output_type: str) -> FileContent:
    """Read a list of users, with one user on each line.

    Args:
        infile: File object to read from
        output_type: Type of output desired (username|email|user_id)

    Returns:
        FileContent: The identifiers in the file, and lines without one
    """
    print_info("Detected plain text file with identifiers")
    rows = [_split_cells(line) for line in infile]
    column = _pick_column(rows, output_type)
    if any(len(cells) > 1 for cells in rows):
        print_info(f"The file has no header. Using column {column + 1}.")

    identifiers: list[str | CsvRowData] = []
    rows_without_value = []
    for line_number, cells in enumerate(rows, start=1):
        cell = cells[column] if column < len(cells) else ""
        cleaned = clean_identifier(cell, preserve_encoded=True)
        if cleaned:
            identifiers.append(cleaned)
        elif any(cells):
            rows_without_value.append(f"line {line_number}")
    return FileContent(identifiers, rows_without_value=rows_without_value)


def _process_csv_file(infile: TextIO, output_type: str) -> FileContent:
    """Process CSV file and extract identifiers with row context.

    Args:
        infile: File object to read from
        output_type: Type of output desired (username|email|user_id)

    Returns:
        FileContent: The identifiers in the file, and rows without one
    """
    reader, headers = _setup_csv_reader(infile)
    if not headers or not reader:
        return FileContent([])

    best_column, user_id_column = _determine_csv_columns(headers, output_type)
    keep_as_is = _is_username_column(best_column, output_type)
    if keep_as_is:
        print_info(f"Column '{best_column}' has usernames. No lookups are needed.")
        user_id_column = None

    identifiers: list[str | CsvRowData] = []
    rows_without_value = []
    for row in reader:
        record = _create_identifier_record(row, best_column, user_id_column)
        if record:
            identifiers.append(record)
        elif any(row.values()):
            rows_without_value.append(f"line {reader.line_num}")
    return FileContent(identifiers, keep_as_is, rows_without_value)


def _setup_csv_reader(
    infile: TextIO,
) -> tuple[csv.DictReader[str] | None, list[str] | None]:
    """Setup CSV reader and validate headers.

    Args:
        infile: File object to read from

    Returns:
        Tuple of (reader, headers) or (None, None) if invalid
    """
    reader = csv.DictReader(infile)
    headers = reader.fieldnames

    if not headers:
        print_error("No headers found in CSV file")
        return None, None

    print_info(f"Available columns: {', '.join(headers)}")
    return reader, list(headers)


def _determine_csv_columns(
    headers: list[str], output_type: str
) -> tuple[str, str | None]:
    """Determine the best column to use and find user_id column for fallback.

    Args:
        headers: List of CSV headers
        output_type: Type of output desired

    Returns:
        Tuple of (best_column, user_id_column)
    """
    best_column = find_best_column(headers, output_type)

    if not best_column:
        print_error(
            "Could not automatically detect identifier column. Available columns:"
        )
        for i, header in enumerate(headers):
            print(f"  {i}: {header}")

        # For automated processing, use first column as fallback
        best_column = headers[0]
        print_info(f"Using first column as fallback: {best_column}")

    print_info(f"Using column: {best_column}")

    # Find user_id column for fallback lookup
    user_id_column = next((h for h in headers if _column_name(h) == "userid"), None)

    return best_column, user_id_column


def _create_identifier_record(
    row: dict[str, str], best_column: str, user_id_column: str | None
) -> str | CsvRowData | None:
    """Create an identifier record from a CSV row.

    Args:
        row: CSV row data
        best_column: Column to extract data from
        user_id_column: User ID column to fall back to (if available)

    Returns:
        Identifier string, CsvRowData object, or None if the row has neither
    """
    cleaned = clean_identifier(row.get(best_column) or "", preserve_encoded=True)
    if not user_id_column:
        return cleaned or None

    user_id = clean_identifier(row.get(user_id_column) or "") or None
    identifier = cleaned or user_id
    return CsvRowData(identifier, user_id, dict(row)) if identifier else None


def _is_username_column(best_column: str, output_type: str) -> bool:
    """Check if usernames are wanted and the column already has them.

    Its values are then used as they are, also if they look like an email.
    """
    return output_type == "username" and "user_name" in best_column.lower()


def _has_output_type(identifier: str, output_type: str) -> bool:
    """Check if an identifier already is of the requested type."""
    if output_type == "user_id":
        return _is_user_id(identifier)
    if output_type == "email":
        return looks_like_email(identifier)
    return "@" not in identifier and not _is_user_id(identifier)


def _check_if_data_available(
    identifiers: list[str | CsvRowData], output_type: str
) -> bool:
    """Check if every identifier already is of the requested type.

    Args:
        identifiers: List of identifiers from CSV or CsvRowData
        output_type: Requested output type (username|email|user_id)

    Returns:
        True if data is already in the correct format
    """
    return bool(identifiers) and all(
        _has_output_type(identifier, output_type)
        for identifier in _extract_final_identifiers(identifiers)
    )


def extract_identifiers_from_csv(
    filename: str = "ids.csv",
    env: str | None = None,
    output_type: str = "user_id",
    interactive: bool = True,
) -> list[str]:
    """Extract user identifiers from CSV with fuzzy column matching.

    Args:
        filename: Input CSV file path
        env: Environment for Auth0 API resolution (dev/prod) - optional but recommended for encoded usernames
        output_type: Type of output desired (username|email|user_id)
        interactive: Whether to prompt user for input (default True, set False for testing)

    Returns:
        List of cleaned identifiers
    """
    return clean_identifier_file(filename, env, output_type, interactive).identifiers


def clean_identifier_file(
    filename: str,
    env: str | None = None,
    output_type: str = "user_id",
    interactive: bool = True,
) -> CleanupResult:
    """Read a CSV file or a plain list and convert its user identifiers.

    Args:
        filename: Input file path
        env: Environment for Auth0 API resolution (dev/prod)
        output_type: Type of output desired (username|email|user_id)
        interactive: Whether to prompt user for input

    Returns:
        CleanupResult: All identifiers, and the ones that could not be converted.
        Both are empty if the file could not be read.
    """
    try:
        with safe_file_read(filename) as infile:
            content = _detect_and_process_file(infile, output_type)
        result = _handle_post_processing(content, output_type, env, interactive)
        if content.rows_without_value:
            user_output(
                f"\n{len(content.rows_without_value)} row(s) have no identifier "
                f"and are not in the output: {', '.join(content.rows_without_value)}",
                style="warning",
            )
        return CleanupResult(
            result.identifiers, [*result.unresolved, *content.rows_without_value]
        )

    except FileOperationError as e:
        print_error(f"Error reading file {filename}: {e}")
        return CleanupResult([], [])
    except csv.Error as e:
        print_error(f"CSV parsing error in {filename}: {e}")
        return CleanupResult([], [])
    except Exception as e:
        print_error(f"Unexpected error processing file {filename}: {e}")
        return CleanupResult([], [])


def _detect_and_process_file(infile: TextIO, output_type: str) -> FileContent:
    """Detect file type and process accordingly.

    Args:
        infile: File object to read from
        output_type: Type of output desired (username|email|user_id)

    Returns:
        FileContent: What was read from the file
    """
    # Store position and read first line
    start_pos = infile.tell()
    first_line = infile.readline()
    if not first_line:
        return FileContent([])

    # Reset file position
    infile.seek(start_pos)

    if _detect_file_type(first_line) == "plain_text":
        return _process_plain_text(infile, output_type)
    return _process_csv_file(infile, output_type)


def _handle_post_processing(
    content: FileContent,
    output_type: str,
    env: str | None,
    interactive: bool,
) -> CleanupResult:
    """Handle post-processing of identifiers including conversion and extraction.

    Args:
        content: What was read from the file
        output_type: Type of output desired
        env: Environment for Auth0 API
        interactive: Whether to prompt user for input

    Returns:
        CleanupResult: Processed identifiers, and the ones not converted
    """
    identifiers = content.identifiers
    if not content.keep_as_is:
        if not _check_if_data_available(identifiers, output_type):
            return _handle_conversion(identifiers, output_type, env, interactive)
        print_info(
            f"CSV already contains {output_type} data. No Auth0 API calls needed."
        )

    # Extract just the identifiers from CsvRowData objects for final output
    return CleanupResult(_extract_final_identifiers(identifiers), [])


def _extract_final_identifiers(identifiers: list[str | CsvRowData]) -> list[str]:
    """Extract final identifiers from mixed list of strings and CsvRowData.

    Args:
        identifiers: List of identifiers or CsvRowData objects

    Returns:
        List of string identifiers
    """
    return [
        item.identifier if isinstance(item, CsvRowData) else item
        for item in identifiers
    ]


def _handle_conversion(
    identifiers: list[str | CsvRowData],
    output_type: str,
    env: str | None = None,
    interactive: bool = True,
) -> CleanupResult:
    """Handle conversion of identifiers to requested output type.

    Args:
        identifiers: List of identifiers or CsvRowData to convert
        output_type: Requested output type
        env: Environment for Auth0 API
        interactive: Whether to prompt user for input

    Returns:
        CleanupResult: Converted identifiers, and the ones not converted. No
        conversion was tried if the user declined it, so then nothing is
        unresolved.
    """
    if env:
        return _convert_to_output_type(identifiers, output_type, env)
    elif interactive:
        print_warning(
            f"Requested output type '{output_type}' but no environment specified."
        )
        chosen_env = choose_option(
            "Fetch this data from Auth0? Type dev or prod, or press Enter to skip:",
            ["dev", "prod"],
        )
        if chosen_env:
            return _convert_to_output_type(identifiers, output_type, chosen_env)
        print_info("Skipping Auth0 data fetch. Using original identifiers.")
    # Non-interactive mode or user declined - return original identifiers
    return CleanupResult(
        _decode_without_lookup(_extract_final_identifiers(identifiers)), []
    )


def _decode_without_lookup(identifiers: list[str]) -> list[str]:
    """Decode encoded usernames when there is no tenant to look them up in."""
    decoded = [clean_identifier(identifier) for identifier in identifiers]
    changed = [
        f"{old} -> {new}"
        for old, new in zip(identifiers, decoded, strict=True)
        if old != new
    ]
    if changed:
        user_output(
            f"\n{len(changed)} encoded username(s) were decoded without looking "
            "them up in Auth0. This is a guess, so check them:",
            style="warning",
        )
        for line in changed:
            user_output(f"  {line}")
    return decoded


def write_identifiers_to_file(
    identifiers: list[str], filename: str = "ids.csv"
) -> bool:
    """Write cleaned identifiers to output file.

    Args:
        identifiers: List of identifiers to write
        filename: Output filename

    Returns:
        True if successful, False otherwise
    """
    try:
        with safe_file_write(filename) as outfile:
            for identifier in identifiers:
                outfile.write(f"{identifier}\n")
        return True

    except FileOperationError as e:
        print_error(f"Error writing to file {filename}: {e}")
        return False
    except Exception as e:
        print_error(f"Unexpected error writing to file {filename}: {e}")
        return False


def _search_user_by_field(
    identifier: str, client: Auth0Client
) -> dict[str, Any] | None:
    """Search for a user in Auth0 by identifier.

    Args:
        identifier: User identifier (email, username, user_id)
        client: Auth0 API client

    Returns:
        User details dictionary or None if not found

    Raises:
        UserLookupError: If the lookup failed or several users match
    """
    if _is_user_id(identifier):
        return get_user_details(identifier, client)

    if looks_like_email(identifier):
        users = get_users_by_email(identifier, client)
    else:
        users = _search_users_by_username(identifier, client)

    # The same email or username can exist in several connections, and these
    # can be different people. Don't guess which one is meant.
    if len(users) > 1:
        user_ids = ", ".join(str(user.get("user_id")) for user in users)
        raise UserLookupError(f"matches several users: {user_ids}")
    return users[0] if users else None


def _search_users_by_username(
    username: str, client: Auth0Client
) -> list[dict[str, Any]]:
    """Find all users with exactly this username, ignoring case.

    Raises:
        UserLookupError: If the search failed
    """
    # A quote in the input would end the value and could add other search terms
    escaped = username.replace("\\", "\\\\").replace('"', '\\"')
    result = client.search_users(f'username:"{escaped}"')
    if not result.success or not isinstance(result.data, dict):
        raise UserLookupError(
            "lookup failed", result.error_message or "unreadable response"
        )

    # The result decides which user a later run changes, so check it here too
    return [
        user
        for user in result.data.get("users") or []
        if str(user.get("username") or "").lower() == username.lower()
    ]


def _extract_output_value(user_details: dict[str, Any], output_type: str) -> str | None:
    """Extract the requested value from user details.

    Args:
        user_details: User details from Auth0 API
        output_type: Requested output type (email|username|user_id)

    Returns:
        The value, or None if the user doesn't have it. A user without a
        username gets their email instead.
    """
    keys = ("username", "email") if output_type == "username" else (output_type,)
    for key in keys:
        value = user_details.get(key)
        if value and isinstance(value, str):
            return value
    return None


def _find_user(item: str | CsvRowData, client: Auth0Client) -> dict[str, Any]:
    """Look up the user of a row, by its identifier and then by its user ID.

    Args:
        item: Identifier string or CsvRowData with fallback user_id
        client: Auth0 API client

    Returns:
        User details

    Raises:
        UserLookupError: If the user could not be determined
    """
    identifier = item.identifier if isinstance(item, CsvRowData) else item
    fallback_user_id = item.user_id if isinstance(item, CsvRowData) else None
    problem = UserLookupError("no such user")
    try:
        user = _search_user_by_field(identifier, client)
    except UserLookupError as e:
        user, problem = None, e

    if user is None and fallback_user_id and _is_user_id(fallback_user_id):
        print_info(
            f"Primary lookup failed for '{identifier}', trying fallback user_id: {fallback_user_id}"
        )
        user = get_user_details(fallback_user_id, client)
    if user is None:
        raise problem
    return user


def _convert_single_identifier(
    item: str | CsvRowData, output_type: str, client: Auth0Client
) -> str:
    """Convert a single identifier to the requested output type.

    Args:
        item: Identifier string or CsvRowData with fallback user_id
        output_type: Requested output type
        client: Auth0 API client

    Returns:
        Converted identifier

    Raises:
        UserLookupError: If it could not be converted
        ValueError: If the user ID is malformed
    """
    identifier = item.identifier if isinstance(item, CsvRowData) else item
    if _has_output_type(identifier, output_type):
        return identifier

    value = _extract_output_value(_find_user(item, client), output_type)
    if value is None:
        raise UserLookupError(f"the user has no {output_type}")
    return value


def _convert_each(
    items: list[str | CsvRowData], output_type: str, client: Auth0Client
) -> tuple[list[str], dict[str, str]]:
    """Convert identifiers one by one, and keep those that can't be converted.

    Once Auth0 refuses the access token, the rest is kept without a lookup. The
    values converted until then are still returned.

    Returns:
        Tuple of (converted, problems): all values in their original order, and
        the reason for each one that was not converted
    """
    converted: list[str] = []
    problems: dict[str, str] = {}
    token_refused = False
    for item in items:
        original = item.identifier if isinstance(item, CsvRowData) else item
        if token_refused and not _has_output_type(original, output_type):
            converted.append(original)
            problems[original] = "not looked up, because Auth0 refused the token"
            continue
        try:
            converted.append(_convert_single_identifier(item, output_type, client))
        except (AuthenticationError, UserLookupError, ValueError) as e:
            token_refused = isinstance(e, AuthenticationError)
            converted.append(original)
            problems[original] = str(e)
    return converted, problems


def _convert_to_output_type(
    identifiers: list[str | CsvRowData], output_type: str, env: str
) -> CleanupResult:
    """Convert identifiers to the requested output type using Auth0 API.

    An identifier that can't be converted is kept as it is and reported.

    Args:
        identifiers: List of user identifiers (emails, user_ids, etc.) or CsvRowData with fallback
        output_type: Desired output type (username|email|user_id)
        env: Environment for Auth0 API calls

    Returns:
        CleanupResult: Converted identifiers, and the ones not converted
    """
    print_info(f"Fetching {output_type} data from Auth0 API...")
    originals = _extract_final_identifiers(identifiers)

    try:
        client = _client_for_env(env)
    except Exception as e:
        print_error(f"Error getting Auth0 credentials: {e}")
        return CleanupResult(originals, originals)

    converted, problems = _convert_each(identifiers, output_type, client)
    if problems:
        user_output(
            f"\n{len(problems)} value(s) could not be converted to {output_type} "
            "and are unchanged in the output:",
            style="warning",
        )
        for original, problem in problems.items():
            user_output(f"  {original}: {problem}")
    return CleanupResult(converted, list(problems))
