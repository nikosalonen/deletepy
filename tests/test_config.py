"""Tests for loading credentials from .env and the shell."""

import pytest

from src.deletepy.core import auth, config

NAMES = ("AUTH0_DOMAIN", "AUTH0_CLIENT_ID", "AUTH0_CLIENT_SECRET")


@pytest.fixture
def env_file(monkeypatch, tmp_path):
    """A folder whose .env disagrees with the exported shell variables."""
    monkeypatch.chdir(tmp_path)
    for name, value in zip(
        NAMES, ("shell.auth0.com", "shell-client-id", "shell-secret"), strict=True
    ):
        monkeypatch.setenv(name, value)
    (tmp_path / ".env").write_text(
        "AUTH0_DOMAIN=dotenv.auth0.com\n"
        "AUTH0_CLIENT_ID=dotenv-client-id\n"
        "AUTH0_CLIENT_SECRET=dotenv-secret\n"
    )


def test_env_file_wins_over_exported_variables(env_file):
    assert config.get_env_config("prod")["domain"] == "dotenv.auth0.com"


def test_token_request_uses_the_tenant_shown_before_it(
    env_file, monkeypatch, mock_response
):
    """The prod resume prompt reads the config before any token is fetched."""
    shown = config.get_env_config("prod")["domain"]
    urls = []
    mock_response.json.return_value = {"access_token": "t"}

    def post(url, **kwargs):
        urls.append(url)
        return mock_response

    monkeypatch.setattr(auth.requests, "post", post)
    auth.get_access_token("prod")

    assert urls == [f"https://{shown}/oauth/token"]
    assert config.get_base_url("prod") == f"https://{shown}"
