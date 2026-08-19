"""
Keycloak provisioning backend.

Talks to a local Keycloak (v26+) via its Admin REST API to create a real
user and assign real group memberships. Falls back cleanly: if Keycloak
isn't reachable, the caller can stay in mock mode.

Env vars (all have sensible local-dev defaults):
    KC_URL       default http://localhost:8080
    KC_REALM     default onboarding
    KC_ADMIN     default admin
    KC_PASSWORD  default admin

Standard library only (urllib) so there's nothing to pip install.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("onboard.keycloak")


class KeycloakError(RuntimeError):
    """Raised when Keycloak can't be reached or returns an error."""


class KeycloakClient:
    def __init__(self, url, realm, admin_user, admin_password):
        self.base = url.rstrip("/")
        self.realm = realm
        self.admin_user = admin_user
        self.admin_password = admin_password
        self._token = None

    # --- low-level helpers -------------------------------------------------

    def _request(self, method, path, data=None, form=None, token=True):
        url = f"{self.base}{path}"
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {self._token}"
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif data is not None:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        else:
            body = None
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=10)
            raw = resp.read()
            return resp.status, resp.headers, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            raise KeycloakError(f"{method} {path} -> {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise KeycloakError(
                f"Cannot reach Keycloak at {self.base} ({e.reason}). "
                f"Is the container running?"
            ) from e

    # --- auth --------------------------------------------------------------

    def authenticate(self):
        status, _, data = self._request(
            "POST",
            "/realms/master/protocol/openid-connect/token",
            form={
                "grant_type": "password",
                "client_id": "admin-cli",
                "username": self.admin_user,
                "password": self.admin_password,
            },
            token=False,
        )
        self._token = data["access_token"]
        log.info("Authenticated to Keycloak as %s", self.admin_user)

    # --- provisioning primitives ------------------------------------------

    def ensure_realm(self):
        status, _, _ = self._request("GET", f"/admin/realms/{self.realm}")
        # GET raises on 404 via HTTPError, so if we get here the realm exists.

    def ensure_group(self, name):
        """Create the group if missing; return its id."""
        _, _, groups = self._request(
            "GET", f"/admin/realms/{self.realm}/groups?search={urllib.parse.quote(name)}"
        )
        for g in groups or []:
            if g["name"] == name:
                return g["id"]
        status, headers, _ = self._request(
            "POST", f"/admin/realms/{self.realm}/groups", data={"name": name}
        )
        # Location header ends with the new group id
        return headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    def create_user(self, account):
        payload = {
            "username": account["username"],
            "email": account["email"],
            "firstName": account["full_name"].split()[0],
            "lastName": account["full_name"].split()[-1],
            "enabled": True,
            "emailVerified": False,
            # Force MFA/credential setup on first login
            "requiredActions": ["CONFIGURE_TOTP", "UPDATE_PASSWORD"],
        }
        status, headers, _ = self._request(
            "POST", f"/admin/realms/{self.realm}/users", data=payload
        )
        return headers["Location"].rstrip("/").rsplit("/", 1)[-1]

    def add_user_to_group(self, user_id, group_id):
        self._request(
            "PUT",
            f"/admin/realms/{self.realm}/users/{user_id}/groups/{group_id}",
        )

    # --- high-level entry point -------------------------------------------

    def provision(self, account):
        """Create the user + groups for one account. Returns the KC user id."""
        self.ensure_realm()
        user_id = self.create_user(account)
        log.info("Created Keycloak user %s (id=%s)", account["username"], user_id)
        for group in account["groups"]:
            gid = self.ensure_group(group)
            self.add_user_to_group(user_id, gid)
        log.info("Added %s to groups: %s", account["username"],
                 ", ".join(account["groups"]))
        return user_id
