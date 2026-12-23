import logging
import signal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from click.testing import CliRunner

from src.deletepy.core.auth0_client import Auth0Client
from src.deletepy.utils import display_utils
from tests.fake_auth0 import BASE_URL, FakeAuth0


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Fail any test that would reach a real tenant.

    A developer's .env holds real credentials, so a missing mock must not turn
    into a real delete.
    """

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to make a real network call")

    monkeypatch.setattr(requests.sessions.Session, "request", refuse)


@pytest.fixture
def cli(monkeypatch, tmp_path):
    """Run the real CLI in an empty folder against an in-memory tenant.

    Set ``cli.auth0`` to a FakeAuth0 with users, write input files with
    ``cli.write`` and call ``cli.run("users", "delete", "u.txt")``.
    """
    from deletepy.cli.main import cli as command
    from deletepy.utils import csv_utils

    # Importing the package twice (deletepy and src.deletepy) loads logging.yaml,
    # which prints INFO lines the installed tool hides. Undo that here, so tests
    # see the same output as a user without -v.
    for name in ("operations", "utils", "utils.checkpoint_manager"):
        child = logging.getLogger(f"deletepy.{name}")
        monkeypatch.setattr(child, "level", logging.NOTSET)
        monkeypatch.setattr(child, "handlers", [])
        monkeypatch.setattr(child, "propagate", True)
    logging.getLogger("deletepy").manager._clear_cache()

    monkeypatch.chdir(tmp_path)
    state = SimpleNamespace(auth0=FakeAuth0(), path=tmp_path, tokens=[])

    def new_token(env):
        state.tokens.append(env)
        return f"token-{len(state.tokens)}"

    def run(*args, answer=None):
        return CliRunner().invoke(command, list(args), input=answer)

    def write(name, *lines):
        (tmp_path / name).write_text("".join(f"{line}\n" for line in lines))

    monkeypatch.setattr("deletepy.cli.commands.get_access_token", new_token)
    monkeypatch.setattr("deletepy.cli.commands.get_base_url", lambda env: BASE_URL)
    csv_utils._client_for_env.cache_clear()  # it would keep an earlier test's token
    monkeypatch.setattr("deletepy.utils.csv_utils.get_access_token", new_token)
    monkeypatch.setattr("deletepy.utils.csv_utils.get_base_url", lambda env: BASE_URL)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(
        "requests.request", lambda **kwargs: state.auth0.request(**kwargs)
    )
    state.run = run
    state.write = write
    return state


@pytest.fixture(autouse=True)
def restore_shutdown_state():
    """Put back the signal handlers and the shutdown flag after each test.

    A test that leaks a handler would otherwise hide that leak from every later
    test, including the one that checks graceful_shutdown() restores them.
    """
    sigint = signal.getsignal(signal.SIGINT)
    sigterm = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGINT, sigint)
    signal.signal(signal.SIGTERM, sigterm)
    display_utils._shutdown_requested = False


@pytest.fixture
def mock_response():
    """Create a mock response object for requests."""
    response = MagicMock()
    response.status_code = 200  # Set default status code
    response.raise_for_status = MagicMock()
    response.json = MagicMock()
    return response


@pytest.fixture
def mock_client():
    """Create a mock Auth0Client for testing.

    Returns a MagicMock with spec=Auth0Client and pre-configured context attributes.
    Individual tests should configure return values on specific methods.
    """
    client = MagicMock(spec=Auth0Client)
    # context is assigned in Auth0Client.__init__, so it isn't visible to
    # MagicMock's spec inspection (which only sees class-level attributes).
    # Attach it explicitly so tests can read context.token / .base_url / .env.
    client.context = MagicMock()
    client.context.token = "test_token"
    client.context.base_url = "https://test.auth0.com"
    client.context.env = "dev"
    return client


@pytest.fixture
def mock_requests(request):
    """Create a mock requests module.

    This fixture patches the `requests` module for test files that still
    use direct HTTP calls (e.g., auth.py for token acquisition).
    """
    # Extract the test file name and map to new module structure
    test_file = request.module.__file__
    test_name = test_file.split("test_")[-1].replace(".py", "")

    # Map test files to their corresponding module paths
    module_mapping = {
        "auth": ["src.deletepy.core.auth"],
        "utils": ["src.deletepy.utils.file_utils"],
    }

    module_paths = module_mapping.get(test_name, [f"src.deletepy.{test_name}"])

    # If only one module, patch it directly
    if len(module_paths) == 1:
        with patch(f"{module_paths[0]}.requests") as mock:
            # Ensure exceptions module is properly mocked
            import requests

            mock.exceptions = requests.exceptions
            yield mock
    else:
        # Multiple modules - patch all of them with the same mock
        patches = []
        try:
            mock = MagicMock()
            # Ensure exceptions module is properly mocked
            import requests

            mock.exceptions = requests.exceptions
            for module_path in module_paths:
                patcher = patch(f"{module_path}.requests", mock)
                patches.append(patcher)
                patcher.start()
            yield mock
        finally:
            for patcher in patches:
                patcher.stop()
