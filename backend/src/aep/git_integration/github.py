"""The connection to a GitHub account, for repositories that are not public.

Git Credential Manager, which comes with Git for Windows, signs in and keeps the access. Sonio only remembers which
account to use. It asks for the access token when it needs it, sends it to GitHub and nowhere else, and never stores it.
"""

import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

import httpx

from aep.domain.errors import AepError, ConflictError, InvalidInputError

_API = "https://api.github.com"
_ACCOUNT = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,98})")
_SIGN_IN_TIMEOUT_S = 600
_PAGES = 5  # of 100 repositories, the most recently changed first


class GitHubError(AepError):
    code = "github_error"
    http_status = 502


class GitHubConnection:
    def __init__(self, folder: Path, transport: httpx.BaseTransport | None = None) -> None:
        self._folder = folder
        self._file = folder / "github.json"
        self._transport = transport
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._signing_in = False
        self._cancelled = False
        self._error: str | None = None

    # What is stored

    @property
    def account(self) -> str | None:
        try:
            account = json.loads(self._file.read_text("utf-8")).get("account")
        except (OSError, ValueError, AttributeError):
            return None
        return account if isinstance(account, str) and _ACCOUNT.fullmatch(account) else None

    def choose(self, account: str) -> None:
        """Use one of the accounts that are signed in on this computer."""
        if account not in (self.accounts() or []):
            raise InvalidInputError("This account is not signed in on this computer.")
        self._folder.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps({"account": account}), "utf-8")

    def disconnect(self) -> None:
        """Stop using the account. The computer stays signed in, because Git and other programs use that as well."""
        self.cancel()
        self._file.unlink(missing_ok=True)

    # Signing in

    def accounts(self) -> list[str] | None:
        """The GitHub accounts that are signed in on this computer, or None without Git Credential Manager."""
        try:
            listed = self._run("github", "list")
        except (OSError, subprocess.SubprocessError):
            return None
        return [a for line in listed.splitlines() if _ACCOUNT.fullmatch(a := line.strip())]

    def status(self) -> dict[str, Any]:
        accounts = self.accounts()
        account = self.account
        with self._lock:
            signing_in, error = self._signing_in, self._error
        return {
            "available": accounts is not None,
            "accounts": accounts or [],
            "account": account if accounts and account in accounts else None,
            "signing_in": signing_in,
            "error": error,
        }

    def sign_in(self) -> None:
        """Open GitHub's own sign-in page in the browser, and wait for its end in the background."""
        before = self.accounts()
        if before is None:
            raise ConflictError("Git Credential Manager is missing. It is part of Git for Windows.")
        with self._lock:
            if self._signing_in:
                raise ConflictError("A sign-in is already open in your browser.")
            self._signing_in, self._cancelled, self._error = True, False, None
        threading.Thread(target=self._wait_for_sign_in, args=(before,), name="github-sign-in", daemon=True).start()

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            process = self._process
        if process:
            process.kill()

    def _wait_for_sign_in(self, before: list[str]) -> None:
        error = None
        try:
            if self._login():
                after = self.accounts() or []
                added = [a for a in after if a not in before]
                if len(chosen := added or after) == 1:  # otherwise the developer chooses from the list
                    self.choose(chosen[0])
            else:
                error = "GitHub did not complete the sign-in. Try again."
        except subprocess.TimeoutExpired:
            error = "The sign-in was not completed within 10 minutes."
        except (OSError, AepError) as exc:
            error = f"The sign-in failed: {exc}"
        finally:
            with self._lock:
                self._signing_in, self._process = False, None
                self._error = None if self._cancelled else error

    def _login(self) -> bool:
        process = subprocess.Popen(
            ["git", "credential-manager", "github", "login", "--browser"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self._lock:
            self._process = process
            if self._cancelled:
                process.kill()
        try:
            return process.wait(_SIGN_IN_TIMEOUT_S) == 0
        except subprocess.TimeoutExpired:
            process.kill()
            raise

    def _run(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "credential-manager", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return done.stdout.decode("utf-8", errors="replace")

    # Using the account

    def address(self, url: str) -> str:
        """The address with the account in it, so that Git uses its access and not that of another account."""
        prefix = "https://github.com/"
        account = self.account
        return f"https://{account}@github.com/{url[len(prefix) :]}" if account and url.startswith(prefix) else url

    def repositories(self) -> list[dict[str, Any]]:
        """The repositories that the account can read, the most recently changed first."""
        account = self.account
        if account is None:
            raise ConflictError("No GitHub account is connected. Connect one in Protocols.")
        headers = {"Authorization": f"Bearer {self._token(account)}", "Accept": "application/vnd.github+json"}
        found: list[dict[str, Any]] = []
        try:
            with httpx.Client(base_url=_API, headers=headers, timeout=20, transport=self._transport) as client:
                for page in range(1, _PAGES + 1):
                    response = client.get("/user/repos", params={"per_page": 100, "sort": "pushed", "page": page})
                    if response.status_code == 401:
                        raise GitHubError("GitHub no longer accepts this sign-in. Sign in again in Protocols.")
                    response.raise_for_status()
                    batch = response.json()
                    found += [
                        {"name": r["full_name"], "url": r["html_url"], "private": bool(r["private"])} for r in batch
                    ]
                    if len(batch) < 100:
                        break
        except httpx.HTTPStatusError as exc:
            raise GitHubError(f"GitHub refused to list the repositories ({exc.response.status_code}).") from exc
        except httpx.HTTPError as exc:
            raise GitHubError("GitHub could not be reached. Check the internet connection.") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise GitHubError("GitHub sent an answer that could not be read.") from exc
        return found

    def request_merge(self, repository: str, branch: str, base: str, title: str, body: str) -> str:
        """Open a pull request for a branch that was pushed before. Returns its address."""
        account = self.account
        if account is None:
            raise ConflictError("No GitHub account is connected. Connect one in Protocols.")
        headers = {"Authorization": f"Bearer {self._token(account)}", "Accept": "application/vnd.github+json"}
        values = {"title": title, "head": branch, "base": base, "body": body}
        try:
            with httpx.Client(base_url=_API, headers=headers, timeout=30, transport=self._transport) as client:
                response = client.post(f"/repos/{repository}/pulls", json=values)
                if response.status_code == 422:  # an earlier attempt may have ended before the answer arrived
                    head = f"{repository.split('/')[0]}:{branch}"
                    existing = client.get(f"/repos/{repository}/pulls", params={"head": head, "state": "open"})
                    if existing.status_code == 200 and (found := existing.json()):
                        return str(found[0]["html_url"])
                if response.status_code >= 400:
                    reason = str(response.json().get("message", ""))[:200]
                    details = "; ".join(str(e.get("message", "")) for e in response.json().get("errors", []))[:300]
                    raise GitHubError(
                        f"The branch {branch} is on GitHub, but the pull request was refused "
                        f"({response.status_code}): {reason}. {details}".strip()
                    )
                return str(response.json()["html_url"])
        except httpx.HTTPError as exc:
            raise GitHubError("GitHub could not be reached. Check the internet connection.") from exc
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise GitHubError("GitHub sent an answer that could not be read.") from exc

    def _token(self, account: str) -> str:
        """Ask Git for the access that is stored on this computer. Nobody is asked to sign in here."""
        question = f"protocol=https\nhost=github.com\nusername={account}\n\n"
        environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
        try:
            done = subprocess.run(
                ["git", "credential", "fill"],
                input=question.encode(),
                capture_output=True,
                timeout=30,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            raise GitHubError("Git could not be asked for the stored sign-in.") from None  # may contain the answer
        answer = dict(line.split("=", 1) for line in done.stdout.decode("utf-8", "replace").splitlines() if "=" in line)
        if done.returncode != 0 or not answer.get("password"):
            raise GitHubError(f"There is no stored sign-in for {account}. Sign in again in Protocols.")
        return answer["password"]
