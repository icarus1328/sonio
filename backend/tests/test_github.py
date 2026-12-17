"""The GitHub connection, with a simulated Git Credential Manager and a simulated GitHub. Nobody signs in here."""

import time

import httpx
import pytest

from aep.domain.errors import ConflictError, InvalidInputError
from aep.git_integration.github import GitHubConnection, GitHubError


class Simulated(GitHubConnection):
    signed_in = ("alice",)
    result = True

    def accounts(self):
        return list(self.signed_in) if self.signed_in is not None else None

    def _login(self):
        if self.result:
            self.signed_in = (*self.signed_in, "bob")
        return self.result

    def _token(self, account):
        return f"token-of-{account}"


def finished(connection):
    for _ in range(100):
        if not (status := connection.status())["signing_in"]:
            return status
        time.sleep(0.02)
    raise AssertionError("still signing in")


def test_an_account_is_chosen_used_and_forgotten(tmp_path):
    connection = Simulated(tmp_path / "secrets")
    address = "https://github.com/o/r.git"
    assert connection.status()["account"] is None and connection.address(address) == address
    with pytest.raises(InvalidInputError):
        connection.choose("mallory")
    connection.choose("alice")
    assert connection.address(address) == "https://alice@github.com/o/r.git"
    assert connection.address("https://example.com/o/r.git") == "https://example.com/o/r.git"
    assert (tmp_path / "secrets/github.json").read_text() == '{"account": "alice"}'  # no token anywhere
    connection.signed_in = ()  # signed out elsewhere
    assert connection.status()["account"] is None
    connection.disconnect()
    assert connection.account is None


def test_signing_in_connects_the_new_account(tmp_path):
    connection = Simulated(tmp_path)
    connection.sign_in()
    assert finished(connection)["account"] == "bob"
    connection.result = False
    connection.sign_in()
    assert "did not complete" in finished(connection)["error"]
    connection.signed_in = None
    with pytest.raises(ConflictError, match="Credential Manager"):
        connection.sign_in()


def test_repositories_are_listed_page_by_page(tmp_path):
    asked = []

    def answer(request):
        asked.append((request.url.host, request.headers["authorization"]))
        page = int(request.url.params["page"])
        count = 100 if page == 1 else 2
        rows = [
            {"full_name": f"o/r{page}-{n}", "html_url": "https://github.com/o/r", "private": n == 0}
            for n in range(count)
        ]
        return httpx.Response(200, json=rows)

    connection = Simulated(tmp_path, httpx.MockTransport(answer))
    with pytest.raises(ConflictError):
        connection.repositories()
    connection.choose("alice")
    found = connection.repositories()
    assert len(found) == 102 and found[0] == {"name": "o/r1-0", "url": "https://github.com/o/r", "private": True}
    assert asked == [("api.github.com", "Bearer token-of-alice")] * 2


@pytest.mark.parametrize(("status", "message"), [(401, "Sign in again"), (403, "refused")])
def test_refusals_are_explained_without_the_token(tmp_path, status, message):
    connection = Simulated(tmp_path, httpx.MockTransport(lambda r: httpx.Response(status, json={})))
    connection.choose("alice")
    with pytest.raises(GitHubError, match=message) as caught:
        connection.repositories()
    assert "token" not in str(caught.value)
