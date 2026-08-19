# IT Onboarding Automation

A small command-line tool that automates the repetitive steps IT runs for
every new hire: provisioning an account, assigning group access by role,
generating a personalised welcome doc, and posting a notification to the
team channel.

Built to remove a recurring manual workflow — the kind of task that, done
by hand for every hire, is slow, inconsistent, and easy to get wrong.

## Why

Manual onboarding has three problems: it's repetitive, it drifts (person A
gets different groups than person B in the same role), and it doesn't scale
when you're hiring quickly. This tool makes role-based access the single
source of truth so every hire in a given role gets exactly the same,
correct setup — in seconds, and in bulk from a CSV.

## What it does

- **Provisions an account** — deterministic `first.last` username + email
- **Assigns groups by role** — role → groups mapping keeps access consistent
- **Generates a welcome doc** — Markdown, with a first-day checklist
- **Notifies the team** — logs the message, or POSTs to Slack if a webhook is set
- **Enforces MFA on first login** — account is created with MFA pending
- **Handles bad input safely** — unknown roles / malformed names are skipped
  and reported; one bad row never aborts a batch

## Usage

```bash
# One hire
python3 onboard.py --name "Jane Smith" --role engineering

# Preview without writing files or notifying
python3 onboard.py --name "Sam Lee" --role sales --dry-run

# Batch from CSV (columns: name,role)
python3 onboard.py --file new_hires.csv
```

Optional real Slack notification:

```bash
export ONBOARD_SLACK_WEBHOOK="https://hooks.slack.com/services/XXX/YYY/ZZZ"
python3 onboard.py --name "Jane Smith" --role engineering
```

No webhook set = the notification is logged instead of sent, so the tool
runs fully offline with zero setup.

## Roles

| Role        | Groups                                          |
|-------------|-------------------------------------------------|
| engineering | all-staff, eng, github, vpn, oncall-readonly    |
| sales       | all-staff, sales, crm, vpn                      |
| support     | all-staff, support, ticketing, vpn              |
| ops         | all-staff, ops, vpn, billing                    |

Add or edit roles in one place: the `ROLE_GROUPS` dict in `onboard.py`.

## Design notes

- **Standard library only** — no dependencies, no install step.
- **Idempotent output** — safe to re-run; docs are regenerated, not duplicated.
- **Fail-soft batches** — errors are collected and reported at the end with a
  summary count, rather than crashing on the first bad row.

## Real provisioning with Keycloak (optional)

By default the tool simulates provisioning. With the `--keycloak` flag it
creates **real users and group memberships** in a local Keycloak (v26+)
identity provider via its Admin REST API — no domain, no paid accounts.

### 1. Start Keycloak in Docker

```bash
docker run --name keycloak -p 8080:8080 \
  -e KC_BOOTSTRAP_ADMIN_USERNAME=admin \
  -e KC_BOOTSTRAP_ADMIN_PASSWORD=admin \
  quay.io/keycloak/keycloak:latest start-dev
```

Wait ~30s, then log in at http://localhost:8080/admin (admin / admin).

### 2. Create a realm called `onboarding`

In the Admin Console: realm dropdown (top-left) → **Create realm** → name it
`onboarding` → Create. (Groups are created automatically by the tool.)

### 3. Provision for real

```bash
python3 onboard.py --name "Jane Smith" --role engineering --keycloak
python3 onboard.py --file new_hires.csv --keycloak
```

The tool authenticates, creates each user, auto-creates any missing groups,
assigns memberships, and sets required first-login actions (configure TOTP /
update password) so **MFA enrolment is enforced on first login**. Verify in
the Admin Console under **Users** and **Groups**.

Config via env vars (defaults shown): `KC_URL=http://localhost:8080`,
`KC_REALM=onboarding`, `KC_ADMIN=admin`, `KC_PASSWORD=admin`.

If Keycloak isn't running, `--keycloak` fails with a clear message; without
the flag the tool stays in offline mock mode.

## Design notes

- **Same interface, swappable backend** — mock and Keycloak paths share the
  role-mapping and batch logic; only `provision()` differs.
- **Standard library only** — even the Keycloak client uses `urllib`, so
  there's nothing to install.
- **Fail-soft batches** — one bad row (or one failed user) is reported without
  aborting the whole run.
