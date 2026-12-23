"""In-memory Auth0 tenant for tests that run the real client and CLI.

Only the HTTP layer is replaced (requests.request), so rate limiting, retries,
token refresh and response parsing all run for real.
"""

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote

BASE_URL = "https://fake.eu.auth0.com"


class FakeResponse:
    """The parts of requests.Response that Auth0Client reads."""

    def __init__(self, status_code: int, data: Any = None) -> None:
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self.text = "" if data is None else json.dumps(data)

    def json(self) -> Any:
        return json.loads(self.text)


def make_user(user_id: str, **fields: Any) -> dict[str, Any]:
    """Build a user whose only identity is the one in the user ID."""
    provider, _, identity_id = user_id.partition("|")
    return {
        "user_id": user_id,
        "email": f"{identity_id}@example.com",
        "identities": [
            {
                "provider": provider,
                "user_id": identity_id,
                "connection": f"{provider}-connection",
                "isSocial": provider != "auth0",
            }
        ],
        **fields,
    }


class FakeAuth0:
    """A tenant that stores users and answers the endpoints DeletePy calls."""

    def __init__(self, *users: dict[str, Any]) -> None:
        self.users = {user["user_id"]: user for user in users}
        self.sessions: dict[str, list[str]] = {}
        self.calls: list[tuple[str, str]] = []
        self.bodies: list[tuple[str, dict[str, Any]]] = []
        # Return a status code (or a FakeResponse) to override one request
        self.intercept: Callable[[str, str, dict[str, Any]], Any] = lambda *_: None

    def called(self, method: str, prefix: str = "") -> list[str]:
        """Paths requested with a method, optionally only those with a prefix."""
        return [p for m, p in self.calls if m == method and p.startswith(prefix)]

    def request(
        self, method: str, url: str, params: Any = None, json: Any = None, **_: Any
    ) -> FakeResponse:
        path = unquote(url.removeprefix(BASE_URL))
        params = params or {}
        self.calls.append((method, path))
        if json is not None:
            self.bodies.append((path, json))
        override = self.intercept(method, path, params)
        if isinstance(override, FakeResponse):
            return override
        if override is not None:
            return FakeResponse(override, {"message": f"status {override}"})
        return self._answer(method, path, params, json)

    def _answer(self, method: str, path: str, params: Any, body: Any) -> FakeResponse:
        if path == "/api/v2/users-by-email":
            found = [u for u in self.users.values() if u["email"] == params["email"]]
            return FakeResponse(200, found)
        if path == "/api/v2/users":
            return FakeResponse(200, {"users": self._search(params.get("q", ""))})
        if path.startswith("/api/v2/grants"):
            return FakeResponse(204)
        if path.startswith("/api/v2/sessions/"):
            for sessions in self.sessions.values():
                if path.rsplit("/", 1)[1] in sessions:
                    sessions.remove(path.rsplit("/", 1)[1])
            return FakeResponse(202)
        rest = path.removeprefix("/api/v2/users/")
        if rest.endswith("/sessions"):
            ids = self.sessions.get(rest.removesuffix("/sessions"), [])
            return FakeResponse(200, {"sessions": [{"id": i} for i in ids]})
        user_id, _, identity = rest.partition("/identities/")
        if user_id not in self.users:
            return FakeResponse(404, {"message": "not found"})
        if identity:
            return self._unlink(user_id, *identity.split("/", 1))
        if method == "DELETE":
            del self.users[user_id]
            return FakeResponse(204)
        if method == "PATCH":
            self.users[user_id].update(body)
        return FakeResponse(200, self.users[user_id])

    def _search(self, query: str) -> list[dict[str, Any]]:
        terms = dict(re.findall(r'([\w.]+):"([^"]*)"', query))
        found = []
        for user in self.users.values():
            identities = user["identities"]
            if "username" in terms and user.get("username") != terms["username"]:
                continue
            if "identities.user_id" in terms and not any(
                i["user_id"] == terms["identities.user_id"] for i in identities
            ):
                continue
            if "identities.provider" in terms and not any(
                i["provider"] == terms["identities.provider"] for i in identities
            ):
                continue
            found.append(user)
        return found

    def _unlink(self, user_id: str, provider: str, identity_id: str) -> FakeResponse:
        user = self.users[user_id]
        user["identities"] = [
            i
            for i in user["identities"]
            if (i["provider"], i["user_id"]) != (provider, identity_id)
        ]
        detached = make_user(f"{provider}|{identity_id}")
        self.users.setdefault(detached["user_id"], detached)
        return FakeResponse(200, user["identities"])
