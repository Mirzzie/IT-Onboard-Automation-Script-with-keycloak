#!/usr/bin/env python3
"""
IT Onboarding Automation
------------------------
Simulates the repetitive steps IT runs for every new hire:
provisioning an account, assigning groups by role, generating a
welcome doc, and posting a notification to the team channel.

Runs fully locally with mock data. No external accounts required.
Set ONBOARD_SLACK_WEBHOOK to POST a real Slack message (optional).

Usage:
    python3 onboard.py --name "Jane Smith" --role engineering
    python3 onboard.py --file new_hires.csv
    python3 onboard.py --name "Sam Lee" --role sales --dry-run
"""

import argparse
import csv
import json
import logging
import os
import re
import sys
import urllib.request
from datetime import date
from pathlib import Path

try:
    from keycloak_backend import KeycloakClient, KeycloakError
except ImportError:  # backend file absent; mock mode still works
    KeycloakClient = None
    KeycloakError = Exception

# Role -> group mapping. In real IT this lives in your IdP / directory;
# here it is the single source of truth so onboarding stays consistent.
ROLE_GROUPS = {
    "engineering": ["all-staff", "eng", "github", "vpn", "oncall-readonly"],
    "sales":       ["all-staff", "sales", "crm", "vpn"],
    "support":     ["all-staff", "support", "ticketing", "vpn"],
    "ops":         ["all-staff", "ops", "vpn", "billing"],
}

DOMAIN = "example.com"
OUTPUT_DIR = Path("output")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("onboard")


def make_username(full_name: str) -> str:
    """first.last -> lowercase, stripped of anything non-alphanumeric."""
    parts = [re.sub(r"[^a-z0-9]", "", p.lower()) for p in full_name.split()]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        raise ValueError(f"Need at least a first and last name, got: {full_name!r}")
    return f"{parts[0]}.{parts[-1]}"


def validate_role(role: str) -> str:
    role = role.lower().strip()
    if role not in ROLE_GROUPS:
        valid = ", ".join(sorted(ROLE_GROUPS))
        raise ValueError(f"Unknown role {role!r}. Valid roles: {valid}")
    return role


def provision_account(full_name: str, role: str) -> dict:
    username = make_username(full_name)
    account = {
        "full_name": full_name,
        "username": username,
        "email": f"{username}@{DOMAIN}",
        "role": role,
        "groups": ROLE_GROUPS[role],
        "start_date": date.today().isoformat(),
        "mfa_enrolled": False,  # forced on first login
    }
    return account


def write_welcome_doc(account: dict) -> Path:
    OUTPUT_DIR.mkdir(exist_ok=True)
    path = OUTPUT_DIR / f"welcome_{account['username']}.md"
    groups = "\n".join(f"- {g}" for g in account["groups"])
    path.write_text(
        f"# Welcome, {account['full_name']}!\n\n"
        f"Your account is ready.\n\n"
        f"- **Email / username:** {account['email']}\n"
        f"- **Role:** {account['role']}\n"
        f"- **Start date:** {account['start_date']}\n\n"
        f"## Group access provisioned\n{groups}\n\n"
        f"## First-day checklist\n"
        f"1. Sign in and set your password.\n"
        f"2. Enrol in MFA (required before you can access anything else).\n"
        f"3. Install the device management profile.\n"
        f"4. Say hi in #general.\n"
    )
    return path


def notify_slack(account: dict, dry_run: bool) -> None:
    text = (
        f":wave: New hire onboarded: *{account['full_name']}* "
        f"({account['email']}) — role: {account['role']}, "
        f"{len(account['groups'])} groups provisioned."
    )
    webhook = os.environ.get("ONBOARD_SLACK_WEBHOOK")
    if dry_run or not webhook:
        log.info("[slack] %s", text)
        return
    try:
        req = urllib.request.Request(
            webhook,
            data=json.dumps({"text": text}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)
        log.info("[slack] notification sent")
    except Exception as e:  # noqa: BLE001 - report, don't crash the run
        log.error("[slack] failed to notify (continuing): %s", e)


def onboard_one(full_name: str, role: str, dry_run: bool, kc=None) -> dict:
    role = validate_role(role)
    account = provision_account(full_name, role)

    if kc is not None and not dry_run:
        # Real provisioning: create the user + groups in Keycloak.
        account["keycloak_user_id"] = kc.provision(account)
    else:
        log.info("Provisioned %s (%s)", account["email"], account["role"])
        log.info("Assigned groups: %s", ", ".join(account["groups"]))

    if dry_run:
        log.info("[dry-run] skipping file + notification side effects")
    else:
        doc = write_welcome_doc(account)
        log.info("Wrote welcome doc: %s", doc)
    notify_slack(account, dry_run)
    return account


def onboard_from_csv(path: str, dry_run: bool, kc=None) -> list:
    results, failures = [], []
    with open(path, newline="") as f:
        for i, row in enumerate(csv.DictReader(f), start=2):  # row 1 = header
            try:
                results.append(onboard_one(row["name"], row["role"], dry_run, kc))
            except (ValueError, KeyError) as e:
                failures.append((i, str(e)))
                log.error("Row %d skipped: %s", i, e)
    log.info("Done: %d onboarded, %d skipped", len(results), len(failures))
    return results


def main() -> int:
    p = argparse.ArgumentParser(description="Onboard a new hire (mock, or real via Keycloak).")
    p.add_argument("--name", help="Full name, e.g. 'Jane Smith'")
    p.add_argument("--role", help="One of: " + ", ".join(sorted(ROLE_GROUPS)))
    p.add_argument("--file", help="CSV with columns: name,role")
    p.add_argument("--dry-run", action="store_true", help="Log actions, write nothing")
    p.add_argument("--keycloak", action="store_true",
                   help="Provision for real against a local Keycloak (v26+)")
    args = p.parse_args()

    # Flags are mutually exclusive: fail loudly rather than silently guessing.
    if args.file and (args.name or args.role):
        p.error("Use either --file OR --name/--role, not both.")
    if not args.file and not (args.name and args.role):
        p.error("Provide either --file, or both --name and --role.")

    kc = None
    if args.keycloak:
        if KeycloakClient is None:
            log.error("keycloak_backend.py not found; cannot use --keycloak.")
            return 1
        kc = KeycloakClient(
            url=os.environ.get("KC_URL", "http://localhost:8080"),
            realm=os.environ.get("KC_REALM", "onboarding"),
            admin_user=os.environ.get("KC_ADMIN", "admin"),
            admin_password=os.environ.get("KC_PASSWORD", "admin"),
        )
        try:
            kc.authenticate()
        except KeycloakError as e:
            log.error("%s", e)
            return 1

    try:
        if args.file:
            onboard_from_csv(args.file, args.dry_run, kc)
        else:
            onboard_one(args.name, args.role, args.dry_run, kc)
    except (ValueError, FileNotFoundError) as e:
        log.error("%s", e)
        return 1
    except KeycloakError as e:
        log.error("Keycloak provisioning failed: %s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
