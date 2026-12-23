"""File operation utilities for Auth0 user management."""

import os
import shutil
import signal
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO, cast

from ..core.exceptions import FileOperationError
from .display_utils import print_warning

# Graceful shutdown handler
shutdown_requested = False


def handle_shutdown(signum: int, frame: Any) -> None:
    """Handle graceful shutdown on interrupt signals."""
    global shutdown_requested
    print_warning("\nShutdown requested. Finishing current operation...")
    shutdown_requested = True


def validate_file_path(file_path: str, operation: str = "access") -> Path:
    """Validate a file path for the specified operation.

    Args:
        file_path: Path to validate
        operation: Type of operation (read, write, access)

    Returns:
        Path object if valid

    Raises:
        FileOperationError: If path is invalid for the operation
    """
    try:
        path = Path(file_path).resolve()
    except (OSError, ValueError) as e:
        raise FileOperationError(f"Invalid file path '{file_path}': {e}") from e

    if operation == "read":
        if not path.exists():
            raise FileOperationError(f"File not found: {path}")
        if not path.is_file():
            raise FileOperationError(f"Path is not a file: {path}")
        if not os.access(path, os.R_OK):
            raise FileOperationError(f"Permission denied reading file: {path}")
    elif operation == "write":
        # Check if parent directory exists and is writable
        parent = path.parent
        if not parent.exists():
            raise FileOperationError(f"Directory does not exist: {parent}")
        if not parent.is_dir():
            raise FileOperationError(f"Parent path is not a directory: {parent}")
        if not os.access(parent, os.W_OK):
            raise FileOperationError(
                f"Permission denied writing to directory: {parent}"
            )

        # If file exists, check if it's writable
        if path.exists():
            if not path.is_file():
                raise FileOperationError(f"Path exists but is not a file: {path}")
            if not os.access(path, os.W_OK):
                raise FileOperationError(f"Permission denied writing to file: {path}")

    return path


@contextmanager
def safe_file_read(
    file_path: str, encoding: str = "utf-8-sig"
) -> Generator[TextIO, None, None]:
    """Context manager for safe file reading with comprehensive error handling.

    Args:
        file_path: Path to the file to read
        encoding: File encoding. The default is UTF-8 and drops the byte order
            mark that Excel and some Windows editors put before the first line.

    Yields:
        File object for reading

    Raises:
        FileOperationError: If file cannot be read
    """
    path = validate_file_path(file_path, "read")

    try:
        with open(path, encoding=encoding) as file:
            yield file
    except PermissionError as e:
        raise FileOperationError(f"Permission denied reading file: {path}") from e
    except IsADirectoryError as e:
        raise FileOperationError(f"Path is a directory, not a file: {path}") from e
    except UnicodeDecodeError as e:
        raise FileOperationError(f"File encoding error in {path}: {e}") from e
    except OSError as e:
        raise FileOperationError(f"OS error reading file {path}: {e}") from e
    except Exception as e:
        raise FileOperationError(f"Unexpected error reading file {path}: {e}") from e


def _restore_backup(backup_path: Path | None, original_path: Path) -> None:
    """Helper function to restore backup file to original path.

    Args:
        backup_path: Path to the backup file (may be None)
        original_path: Path to restore the backup to
    """
    if backup_path and backup_path.exists():
        try:
            shutil.move(backup_path, original_path)
        except Exception:
            # Silently ignore backup restoration failures
            pass


@contextmanager
def safe_file_write(
    file_path: str, encoding: str = "utf-8", mode: str = "w"
) -> Generator[TextIO, None, None]:
    """Context manager for safe file writing with comprehensive error handling.

    Args:
        file_path: Path to the file to write
        encoding: File encoding (default: utf-8)
        mode: File mode (default: w)

    Yields:
        File object for writing

    Raises:
        FileOperationError: If file cannot be written
    """
    path = validate_file_path(file_path, "write")

    # Create a backup if file exists and we're overwriting
    backup_path: Path | None = None
    if mode in ["w", "wt"] and path.exists():
        backup_path = path.with_suffix(path.suffix + ".backup")
        try:
            shutil.copy2(path, backup_path)
        except Exception:
            # Continue without backup if backup creation fails
            backup_path = None

    try:
        with open(path, mode, encoding=encoding) as file:
            yield cast(TextIO, file)

        # Remove backup on successful write
        if backup_path and backup_path.exists():
            backup_path.unlink()

    except PermissionError as e:
        _restore_backup(backup_path, path)
        raise FileOperationError(f"Permission denied writing to file: {path}") from e
    except OSError as e:
        _restore_backup(backup_path, path)
        raise FileOperationError(f"OS error writing to file {path}: {e}") from e
    except Exception as e:
        _restore_backup(backup_path, path)
        raise FileOperationError(f"Unexpected error writing to file {path}: {e}") from e


def read_user_ids(filepath: str) -> list[str]:
    """Read user IDs from a file.

    Args:
        filepath: Path to file containing user IDs

    Returns:
        List of sanitized, non-empty lines

    Raises:
        FileOperationError: If the file cannot be read
    """
    return list(read_user_ids_generator(filepath))


def read_user_ids_generator(filepath: str) -> Generator[str, None, None]:
    """Read user IDs from a file one at a time.

    The lines can be emails, user IDs or other identifiers, so the caller
    checks their format.

    Args:
        filepath: Path to file containing user IDs

    Yields:
        Sanitized, non-empty lines

    Raises:
        FileOperationError: If the file cannot be read. An unreadable file must
            not look like an empty one.
    """
    from .validators import SecurityValidator

    with safe_file_read(filepath) as file:
        for line in file:
            sanitized_line = SecurityValidator.sanitize_user_input(line)
            if sanitized_line:
                yield sanitized_line


def setup_signal_handlers() -> None:
    """Setup signal handlers for graceful shutdown."""
    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)


def check_shutdown_requested() -> bool:
    """Check if a shutdown has been requested.

    Returns:
        True if shutdown was requested
    """
    return shutdown_requested
