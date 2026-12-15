#!/usr/bin/env python3
"""Private collective reception bootstrap, runtime verification, and individual tester creation.

Strictly reserved for the isolated collective reception database (`ergon_collective_uat`).
- `--mode migrate`: idempotent ERP + TitanSign migrations + least-privilege
  runtime role setup (`ergon_collective_app`, NOSUPERUSER). Never resets tester data.
- `--mode seed-initial`: runs ONLY once on initial reception deployment; seeds
  canonical role catalog, synthetic demo datasets, and 5 baseline reception accounts.
  Reads host-generated passwords from stdin JSON (`{"passwords": {username: pwd}}`)
  so no host secret directory is ever bind-mounted into the non-root container.
- `--mode verify-runtime`: connects as `ergon_collective_app` (non-superuser) and
  verifies `public` + `titansign` runtime privileges.
- `--mode add-tester`: creates an individual Ergon employee reception account
  (never superuser/staff), reading its host-generated password from stdin JSON
  (`{"password": "..."}`) — never from CLI args or environment variables.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

_SAFE_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_SAFE_USERNAME_RE = re.compile(r"^[A-Za-z0-9._@-]{2,150}$")

ROLE_PRESETS: dict[str, dict[str, object]] = {
    "direction": {
        "label": "Direction / Gérance",
        "company_roles": ("owner_manager",),
        "group_roles": (),
    },
    "commercial": {
        "label": "Commercial",
        "company_roles": (),
        "group_roles": ("reservation_sensitive_operator",),
    },
    "comptable": {
        "label": "Comptabilité / Caisse",
        "company_roles": ("accountant",),
        "group_roles": ("cashbox_supervisor",),
    },
    "logistique": {
        "label": "Logistique / Magasinier",
        "company_roles": ("storekeeper",),
        "group_roles": (),
    },
    "sans_role": {
        "label": "Sans rôle (contrôle négatif)",
        "company_roles": (),
        "group_roles": (),
    },
}


def _require_collective_guard() -> None:
    if os.environ.get("ERGON_COLLECTIVE_ISOLATED") != "1":
        raise SystemExit("ERROR: ERGON_COLLECTIVE_ISOLATED=1 is required.")
    db_name = os.environ.get("POSTGRES_DB", "")
    if db_name != "ergon_collective_uat":
        raise SystemExit(
            f"ERROR: refusing to run outside isolated DB 'ergon_collective_uat' (got {db_name!r})."
        )


def _validate_sql_identifier(value: str, label: str) -> str:
    if not _SAFE_SQL_IDENT_RE.fullmatch(value):
        raise SystemExit(f"ERROR: invalid {label} SQL identifier.")
    return value


def _ensure_public_grants(connection, app_role: str) -> None:
    role = _validate_sql_identifier(app_role, "ERGON_COLLECTIVE_PG_APP_USER")
    with connection.cursor() as cur:
        cur.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        cur.execute(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"'
        )
        cur.execute(
            f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{role}"'
        )


def _run_migrations() -> None:
    import django

    django.setup()

    from django.core.management import call_command
    from django.db import connection

    app_role = _validate_sql_identifier(
        os.environ["ERGON_COLLECTIVE_PG_APP_USER"], "ERGON_COLLECTIVE_PG_APP_USER"
    )
    app_password = os.environ["ERGON_COLLECTIVE_PG_APP_PASSWORD"]
    schema = _validate_sql_identifier(
        os.environ.get("TITANSIGN_SCHEMA", "titansign"), "TITANSIGN_SCHEMA"
    )

    call_command("migrate", "--noinput", verbosity=0)

    with connection.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [app_role])
        exists = cur.fetchone() is not None
        if exists:
            cur.execute(
                f'ALTER ROLE "{app_role}" WITH LOGIN PASSWORD %s '
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS",
                [app_password],
            )
        else:
            cur.execute(
                f'CREATE ROLE "{app_role}" LOGIN PASSWORD %s '
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS",
                [app_password],
            )
        cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
            "AND (tablename LIKE 'signatures_%' OR tablename LIKE 'titansign_%')"
        )
        leaked = cur.fetchall()
        if leaked:
            raise SystemExit(f"ERROR: TitanSign tables leaked into public schema: {leaked}")

    _ensure_public_grants(connection, app_role)

    call_command(
        "migrate_titansign",
        schema=schema,
        create_schema=True,
        runtime_role=app_role,
        apply_grants=True,
        verbosity=0,
    )
    print("COLLECTIVE_MIGRATIONS_AND_GRANTS_OK")


def _assign_preset(user, preset_key: str) -> None:
    from django.contrib.auth.models import Group

    from apps.identity.models import ApplicationRole, UserRoleAssignment

    preset = ROLE_PRESETS[preset_key]
    for slug in preset["company_roles"]:
        role_obj = ApplicationRole.objects.get(slug=slug)
        UserRoleAssignment.objects.get_or_create(
            user=user,
            role=role_obj,
            is_active=True,
            revoked_at__isnull=True,
            defaults={"assigned_by": None},
        )
    for group_name in preset["group_roles"]:
        grp, _ = Group.objects.get_or_create(name=group_name)
        user.groups.add(grp)


def _read_stdin_json() -> dict[str, object]:
    raw = sys.stdin.read()
    if not raw.strip():
        raise SystemExit("ERROR: JSON payload required on stdin.")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise SystemExit("ERROR: JSON object expected on stdin.")
    return data


def _run_initial_seed() -> None:
    payload = _read_stdin_json()
    passwords = payload.get("passwords")
    if not isinstance(passwords, dict):
        raise SystemExit("ERROR: 'passwords' mapping required in stdin JSON.")

    import django

    django.setup()

    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connection, transaction
    from django.test import override_settings

    app_role = _validate_sql_identifier(
        os.environ["ERGON_COLLECTIVE_PG_APP_USER"], "ERGON_COLLECTIVE_PG_APP_USER"
    )
    call_command("sync_company_role_catalog", verbosity=0)
    with override_settings(DEBUG=True):
        for cmd in (
            "seed_demo_customers",
            "seed_demo_inventory",
            "seed_demo_availability",
            "seed_demo_reservation_drafts",
            "seed_demo_hahitantsoa_event_drafts",
        ):
            call_command(cmd, verbosity=0)

    User = get_user_model()
    baseline_specs = (
        ("recette_direction", "direction", "Rindra", "Direction"),
        ("recette_commercial", "commercial", "Tiana", "Commercial"),
        ("recette_comptable", "comptable", "Miora", "Comptabilite"),
        ("recette_logistique", "logistique", "Hery", "Logistique"),
        ("recette_sans_role", "sans_role", "Nivo", "SansRole"),
    )
    with transaction.atomic():
        for username, preset_key, first_name, last_name in baseline_specs:
            pwd = passwords.get(username)
            if not isinstance(pwd, str) or len(pwd) < 16:
                raise SystemExit(f"ERROR: valid password missing for baseline user '{username}'.")
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "email": f"{username}@recette.ergon.lan",
                    "first_name": first_name,
                    "last_name": last_name,
                    "is_active": True,
                    "is_staff": False,
                    "is_superuser": False,
                },
            )
            if created:
                user.set_password(pwd)
                user.is_active = True
                user.is_staff = False
                user.is_superuser = False
                user.save()
            _assign_preset(user, preset_key)

    _ensure_public_grants(connection, app_role)
    print("COLLECTIVE_INITIAL_SEED_OK")


def _add_tester(
    *,
    username: str,
    email: str,
    first_name: str,
    last_name: str,
    role_preset: str,
) -> None:
    if role_preset not in ROLE_PRESETS:
        raise SystemExit(
            f"ERROR: role invalide {role_preset!r} (attendu: {', '.join(ROLE_PRESETS)})."
        )
    if not _SAFE_USERNAME_RE.fullmatch(username):
        raise SystemExit(
            "ERROR: identifiant invalide (2..150 caractères alphanumériques ou ._@- uniquement)."
        )
    for field_name, val in (("first_name", first_name), ("last_name", last_name), ("email", email)):
        if any(ord(c) < 32 for c in val):
            raise SystemExit(f"ERROR: caractères de contrôle interdits dans {field_name}.")

    payload = _read_stdin_json()
    pwd = payload.get("password")
    if not isinstance(pwd, str) or len(pwd) < 16:
        raise SystemExit("ERROR: valid 'password' (>=16 chars) required on stdin.")

    import django

    django.setup()

    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import transaction

    call_command("sync_company_role_catalog", verbosity=0)
    User = get_user_model()
    with transaction.atomic():
        if User.objects.filter(username=username).exists():
            raise SystemExit(
                f"ERROR: le compte '{username}' existe déjà (refus d'écrasement)."
            )
        user = User.objects.create_user(
            username=username,
            email=email or f"{username}@recette.ergon.lan",
            password=pwd,
            first_name=first_name,
            last_name=last_name,
            is_active=True,
            is_staff=False,
            is_superuser=False,
        )
        _assign_preset(user, role_preset)

    print(f"COLLECTIVE_TESTER_CREATED username={username} role={role_preset}")


def _verify_runtime_role() -> None:
    import django

    django.setup()

    from django.db import connection

    from apps.signatures.evidence_guards import require_evidence_runtime_privileges
    from apps.signatures.provisioning import require_operational_runtime_ready

    schema = _validate_sql_identifier(
        os.environ.get("TITANSIGN_SCHEMA", "titansign"), "TITANSIGN_SCHEMA"
    )
    expected_role = os.environ["POSTGRES_USER"]

    with connection.cursor() as cur:
        cur.execute("SELECT current_user, usesuper FROM pg_user WHERE usename = current_user")
        current_user, is_super = cur.fetchone()
        if current_user != expected_role:
            raise SystemExit(
                f"ERROR: expected runtime DB user {expected_role!r}, connected as {current_user!r}"
            )
        if is_super:
            raise SystemExit("ERROR: collective reception runtime MUST NOT run as superuser.")
        require_evidence_runtime_privileges(cur, schema=schema, runtime_role=current_user)
        require_operational_runtime_ready(cur, schema=schema, require_paper_scan=True)
    print(
        f"COLLECTIVE_RUNTIME_ROLE_VERIFIED_OK role={current_user} superuser=False schema={schema}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Ergon private collective reception bootstrap")
    parser.add_argument(
        "--mode",
        choices=("migrate", "seed-initial", "verify-runtime", "add-tester"),
        required=True,
    )
    parser.add_argument("--username", default="")
    parser.add_argument("--email", default="")
    parser.add_argument("--first-name", default="")
    parser.add_argument("--last-name", default="")
    parser.add_argument("--role", default="commercial")
    args = parser.parse_args()
    _require_collective_guard()

    if args.mode == "migrate":
        _run_migrations()
    elif args.mode == "seed-initial":
        _run_initial_seed()
    elif args.mode == "add-tester":
        if not args.username:
            raise SystemExit("ERROR: --username is required.")
        _add_tester(
            username=args.username,
            email=args.email,
            first_name=args.first_name,
            last_name=args.last_name,
            role_preset=args.role,
        )
    else:
        _verify_runtime_role()


if __name__ == "__main__":
    main()
