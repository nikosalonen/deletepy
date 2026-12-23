"""Display utilities for user interaction and progress display.

This module provides:
- Terminal color constants
- Progress bar display (including live_progress context manager)
- Graceful shutdown handling
- User confirmation prompts
- Backward-compatible re-exports from output module
"""

import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from types import FrameType
from typing import Protocol

# Re-export print functions from output module for backward compatibility
from .output import (
    print_error,
    print_info,
    print_section_header,
    print_success,
    print_warning,
)

# Get logger for this module - using standard logging to avoid circular import
logger = logging.getLogger("deletepy.utils.display_utils")

# =============================================================================
# Terminal Color Constants
# =============================================================================

RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
RESET = "\033[0m"


def _supports_ansi() -> bool:
    """Check if the terminal supports ANSI escape sequences.

    Returns:
        True if ANSI sequences are supported, False otherwise.
    """
    import os

    # Check for dumb terminal
    if os.environ.get("TERM", "") == "dumb":
        return False

    # Check if stdout is a TTY
    if not sys.stdout.isatty():
        return False

    return True


# =============================================================================
# Shutdown Handling
# =============================================================================

# Global flag for shutdown requests
_shutdown_requested = False


def setup_shutdown_handler() -> None:
    """Setup signal handlers for graceful shutdown."""
    from .logging_utils import get_logger

    logger = get_logger(__name__)

    def signal_handler(signum: int, frame: FrameType | None) -> None:
        global _shutdown_requested
        _shutdown_requested = True
        # Use logging instead of raw print for better tracking
        logger.warning(
            "⚠️  Shutdown requested. Finishing current operation...",
            extra={"signal": signal.Signals(signum).name, "operation": "shutdown"},
        )

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)


def shutdown_requested() -> bool:
    """Check if shutdown has been requested."""
    return _shutdown_requested


def _write_notice(message: bytes) -> None:
    """Write a notice to stderr from inside a signal handler.

    os.write, not print or logging: the signal can land while the main thread
    is writing to the same buffered stream, and a buffered write from here
    would then raise "reentrant call" and turn the stop into a failure.
    """
    try:
        os.write(2, message)
    except OSError:
        pass


def _request_shutdown(signum: int, frame: FrameType | None) -> None:
    """Signal handler: the first signal asks to stop, the second stops now."""
    global _shutdown_requested
    if _shutdown_requested:
        raise KeyboardInterrupt
    _shutdown_requested = True
    _write_notice(
        b"\nShutdown requested. Finishing the current user, then saving the "
        b"checkpoint. Press Ctrl-C again to stop immediately.\n"
    )


def _defer_shutdown(signum: int, frame: FrameType | None) -> None:
    """Signal handler: note the signal and let the current step finish."""
    _write_notice(
        b"\nAll users are processed and saved. Finishing the summary, then exiting.\n"
    )


@contextmanager
def _signal_handlers(
    handler: Callable[[int, FrameType | None], None],
) -> Generator[None, None, None]:
    """Install handler for SIGINT and SIGTERM, and restore the previous ones."""
    # signal.signal() only works in the main thread.
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    previous_sigint = signal.signal(signal.SIGINT, handler)
    previous_sigterm = signal.signal(signal.SIGTERM, handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)


@contextmanager
def graceful_shutdown() -> Generator[None, None, None]:
    """Turn the first Ctrl-C or SIGTERM into a shutdown request.

    Inside the block, loops that check shutdown_requested() stop at a safe
    point and save their checkpoint. A second signal raises KeyboardInterrupt,
    so a stuck run can still be stopped. The previous handlers and the flag
    are restored on exit, so prompts outside the block keep normal Ctrl-C.
    """
    global _shutdown_requested

    _shutdown_requested = False
    try:
        with _signal_handlers(_request_shutdown):
            yield
    finally:
        _shutdown_requested = False


@contextmanager
def deferred_shutdown() -> Generator[None, None, None]:
    """Hold off Ctrl-C and SIGTERM until a short, must-finish step is done.

    Use it for work that runs after everything is saved, such as the final
    summary. Stopping there would only cut the report short, so a signal
    inside the block prints a notice and the block runs to the end. The
    caller then returns as normal, so the process still exits soon after.
    """
    with _signal_handlers(_defer_shutdown):
        yield


# =============================================================================
# Progress Display
# =============================================================================

# Try to import Rich for prettier progress bars
try:
    from rich.progress import (
        BarColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TaskProgressColumn,
        TextColumn,
        TimeRemainingColumn,
    )

    _RICH_PROGRESS_AVAILABLE = True
except ImportError:
    _RICH_PROGRESS_AVAILABLE = False


def clear_progress_line() -> None:
    """Clear the current progress line and ensure clean output state.

    Call this before any log output that follows a progress bar to avoid
    text corruption from mixed stdout/stderr output.

    Uses ANSI erase-to-end-of-line sequence when supported, falls back to
    fixed-space overwrite for dumb terminals.
    """
    if _supports_ansi():
        # Use ANSI escape: carriage return + erase to end of line
        sys.stdout.write("\r\x1b[K")
    else:
        # Fallback: clear with spaces (assuming max 100 char progress bar)
        sys.stdout.write("\r" + " " * 100 + "\r")
    sys.stdout.flush()
    # Also flush stderr to ensure proper ordering
    sys.stderr.flush()


def show_progress(current: int, total: int, operation: str = "Processing") -> None:
    """Display a progress bar.

    Args:
        current: Current item number (1-based)
        total: Total number of items
        operation: Description of the operation being performed
    """
    if total == 0:
        return

    percentage = (current / total) * 100
    bar_length = 30
    filled_length = int(bar_length * current // total)

    bar = "█" * filled_length + "░" * (bar_length - filled_length)

    # Clear the line and show progress
    sys.stdout.write(f"\r{operation}: [{bar}] {percentage:.1f}% ({current}/{total})")
    sys.stdout.flush()

    if current == total:
        # Clear the progress line and move to next line
        clear_progress_line()
        print()  # New line when complete


class _AdvanceCallable(Protocol):
    def __call__(self, step: int = 1) -> None: ...


@contextmanager
def live_progress(
    total: int, operation: str = "Processing"
) -> Generator[_AdvanceCallable, None, None]:
    """Context manager for a live Rich progress bar pinned to the bottom.

    Log messages (via RichHandler on the shared stderr console) automatically
    scroll above the progress bar while it is active.

    Falls back to the ASCII ``show_progress`` when Rich is not available.

    Args:
        total: Total number of items to process.
        operation: Label shown next to the progress bar.

    Yields:
        A callable ``advance(step=1)`` to increment the progress bar.

    Example::

        with live_progress(len(items), "Deleting users") as advance:
            for item in items:
                process(item)
                advance()
    """
    if total == 0:
        yield lambda step=1: None
        return

    if not _RICH_PROGRESS_AVAILABLE:
        counter = {"current": 0}

        def _ascii_advance(step: int = 1) -> None:
            counter["current"] += step
            show_progress(counter["current"], total, operation)

        try:
            yield _ascii_advance
        finally:
            clear_progress_line()
        return

    from .rich_utils import get_stderr_console

    progress = Progress(
        SpinnerColumn(),
        TextColumn(f"[bold blue]{operation}"),
        BarColumn(bar_width=30),
        TaskProgressColumn(),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        console=get_stderr_console(),
    )
    with progress:
        task_id = progress.add_task("", total=total)
        yield lambda step=1: progress.advance(task_id, advance=step)


# =============================================================================
# User Confirmation
# =============================================================================
#
# Every prompt reads its answer through _read_answer, so all prompts behave
# the same: Ctrl-C or a closed input (Ctrl-D, a pipe that ended) cancels
# instead of crashing, and every refusal ends with the same "Cancelled." line.
# Production work shows one summary layout (confirm_in_production). Anything
# that changes users there needs a typed word, not a single keypress.

_MAX_ATTEMPTS = 3

# Production prompt per batch user operation: the word to type, the summary
# (formatted with the user count) and what happens to each user.
_PRODUCTION_OPERATIONS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "block": (
        "block",
        "Block {users}",
        (
            "Blocked users can't log in. You can unblock them later.",
            "Their sessions and application grants are revoked. "
            "That part cannot be undone.",
        ),
    ),
    "delete": (
        "delete",
        "Delete {users}",
        (
            "Each user is removed from Auth0 with all their data.",
            "This cannot be undone.",
        ),
    ),
    "revoke-grants-only": (
        "revoke",
        "Revoke sessions and grants for {users}",
        (
            "Each user is logged out everywhere, and apps can no longer "
            "refresh their tokens.",
            "Users can still log in again.",
        ),
    ),
    "rotate-password": (
        "rotate",
        "Set a new random password for {users}",
        (
            "Their current passwords stop working. This cannot be undone.",
            "The new passwords are not shown or saved, so users must reset "
            "their password to log in again.",
            "Sessions and grants are not revoked. Users without a database "
            "account are skipped.",
        ),
    ),
}


def count_of(count: int, noun: str) -> str:
    """Format a count with a singular or plural noun: "1 user", "3 users"."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _read_answer(prompt: str) -> str | None:
    """Show a prompt and read one line.

    Returns:
        str | None: The sanitized answer without surrounding spaces, or None
        if the input was closed or the user pressed Ctrl-C
    """
    from .validators import SecurityValidator

    # Flush both streams so log lines don't land in the middle of the prompt
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        raw_answer = input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()  # end the prompt line
        return None
    return SecurityValidator.sanitize_user_input(raw_answer).strip()


def _cancel(reason: str | None = None) -> bool:
    """Print why a prompt was refused, then "Cancelled.". Always returns False."""
    if reason:
        print(f"{YELLOW}{reason}{RESET}")
    print("Cancelled.")
    return False


def confirm_action(question: str, default: bool = False) -> bool:
    """Ask a yes/no question.

    Accepts y, yes, n and no in any case. An empty answer picks the default.
    Anything else asks again, up to three times. Ctrl-C or a closed input
    always means no.

    Args:
        question: The question, e.g. "Delete checkpoint abc?"
        default: The answer for an empty reply

    Returns:
        bool: True if the user said yes
    """
    hint = "Y/n" if default else "y/N"
    for _ in range(_MAX_ATTEMPTS):
        answer = _read_answer(f"{question} [{hint}]: ")
        if answer is None:
            return _cancel()
        answer = answer.lower()
        if answer in ("y", "yes") or (not answer and default):
            return True
        if answer in ("n", "no") or not answer:
            return _cancel()
        print("Please answer y or n.")
    return _cancel("No clear answer.")


def confirm_by_typing(word: str) -> bool:
    """Ask the user to type a word to go ahead.

    Use it for work that is hard to undo. There is no second try: a wrong
    word cancels, so a habit of typing "y" can't approve the change.

    Args:
        word: The word to type (compared without case)

    Returns:
        bool: True if the user typed the word
    """
    answer = _read_answer(f"Type '{word}' to continue, or press Enter to cancel: ")
    if answer is None or not answer:
        return _cancel()
    if answer.lower() == word.lower():
        return True
    return _cancel(f"You typed '{answer}', not '{word}'.")


def confirm_in_production(
    summary: str,
    details: Sequence[str] = (),
    *,
    tenant: str | None,
    confirm_word: str | None = None,
    warnings: Sequence[str] = (),
) -> bool:
    """Show what is about to happen in production, then ask to confirm.

    Args:
        summary: One line saying what happens, e.g. "Delete 3 users"
        details: Facts the user should know, one per line
        tenant: Auth0 domain the run will use, or None if unknown
        confirm_word: Word the user must type. Use it for anything that
            changes users. Without it, a y/N question is asked.
        warnings: Extra effects to point out, such as enabled flags

    Returns:
        bool: True if the user confirmed
    """
    print(f"\n{RED}PRODUCTION{RESET} (tenant: {tenant or 'unknown'})")
    print(summary)
    for line in details:
        print(f"  - {line}")
    for warning in warnings:
        print(f"  {YELLOW}! {warning}{RESET}")
    if confirm_word:
        return confirm_by_typing(confirm_word)
    return confirm_action("Continue?")


def confirm_production_operation(
    operation: str,
    total_users: int,
    rotate_password: bool = False,
    force_otp: bool = False,
    *,
    tenant: str | None = None,
) -> bool:
    """Confirm a batch user operation, such as block or delete, in prod.

    Args:
        operation: The operation to be performed
        total_users: Total number of users to be processed
        rotate_password: Whether password rotation is enabled
        force_otp: Whether the requiresAdditionalVerification flag will be set
        tenant: Auth0 domain the run will use, shown in the summary

    Returns:
        bool: True if confirmed, False otherwise

    Raises:
        ValueError, TypeError: If the operation or user count is not valid
    """
    sanitized_operation = _validated_operation(operation, total_users)
    word, summary, details = _PRODUCTION_OPERATIONS.get(
        sanitized_operation,
        (
            sanitized_operation,
            f"Run {sanitized_operation} on {{users}}",
            ("This changes user data in production.",),
        ),
    )
    warnings = []
    if rotate_password:
        warnings.append(
            "--rotate-password: each user gets a new random password, so their "
            "current password stops working."
        )
    if force_otp:
        warnings.append(
            "--force-otp: sets app_metadata.requiresAdditionalVerification=true "
            "on each user."
        )
    return confirm_in_production(
        summary.format(users=count_of(total_users, "user")),
        details,
        tenant=tenant,
        confirm_word=word,
        warnings=warnings,
    )


def _validated_operation(operation: str, total_users: int) -> str:
    """Check the production prompt arguments and return the sanitized operation.

    Raises:
        ValueError: If operation is empty or total_users is not positive
        TypeError: If parameters are not of expected types
    """
    if not isinstance(operation, str):
        raise TypeError(f"Operation must be a string, got {type(operation).__name__}")
    if not isinstance(total_users, int):
        raise TypeError(
            f"Total users must be an integer, got {type(total_users).__name__}"
        )

    from .validators import SecurityValidator

    sanitized_operation = SecurityValidator.sanitize_user_input(operation)
    if not sanitized_operation:
        raise ValueError("Operation cannot be empty or contain invalid characters")
    if total_users <= 0:
        raise ValueError(f"Total users must be a positive integer, got {total_users}")
    return sanitized_operation


def choose_option(question: str, choices: Sequence[str]) -> str | None:
    """Ask the user to type one of a few words.

    Anything not in the list asks again, up to three times.

    Args:
        question: The question, ending with how to answer
        choices: Accepted answers, in lower case

    Returns:
        str | None: The chosen word in lower case, or None if the user pressed
        Enter, pressed Ctrl-C, closed the input or gave no valid answer
    """
    for _ in range(_MAX_ATTEMPTS):
        answer = _read_answer(f"{question} ")
        if not answer:
            return None
        if answer.lower() in choices:
            return answer.lower()
        print(f"Please type one of: {', '.join(choices)}.")
    return None


# =============================================================================
# Module Exports
# =============================================================================

__all__ = [
    # Terminal colors
    "RED",
    "GREEN",
    "YELLOW",
    "CYAN",
    "RESET",
    # Shutdown handling
    "setup_shutdown_handler",
    "shutdown_requested",
    "graceful_shutdown",
    "deferred_shutdown",
    # Progress display
    "live_progress",
    # User confirmation
    "choose_option",
    "confirm_action",
    "confirm_by_typing",
    "confirm_in_production",
    "confirm_production_operation",
    "count_of",
    # Re-exported from output module
    "print_error",
    "print_info",
    "print_section_header",
    "print_success",
    "print_warning",
]
