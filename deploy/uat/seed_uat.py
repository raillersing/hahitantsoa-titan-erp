#!/usr/bin/env python3
"""Isolated Ergon UAT bootstrap, least-privilege role setup, and runtime verification.

Strictly reserved for the local isolated UAT database (`ergon_uat_erp`).
Never prints credentials or secrets to stdout/stderr; generated per-tester
passwords are written exclusively to the private state credentials file
(`chmod 0600`) outside the Git repository.
"""

from __future__ import annotations

import argparse
import os
import secrets
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


UAT_ACCOUNTS: tuple[dict[str, object], ...] = (
    {
        "profile": "Direction",
        "username": "uat_direction",
        "email": "uat.direction@ergon.local",
        "first_name": "Rindra",
        "last_name": "Direction",
        "company_roles": ("owner_manager",),
        "group_roles": (),
        "scope_summary": "Gérance métier complète (Titan, Hahitantsoa, finance, RH, audit, revue indépendante 4-yeux).",
    },
    {
        "profile": "Commercial",
        "username": "uat_commercial",
        "email": "uat.commercial@ergon.local",
        "first_name": "Tiana",
        "last_name": "Commercial",
        "company_roles": (),
        "group_roles": ("reservation_sensitive_operator",),
        "scope_summary": "Clients, proformas, contrats V1, avenants V2/V3, capture interne/scan TitanSign, caisse/logistique opérateur.",
    },
    {
        "profile": "Comptabilité",
        "username": "uat_comptable",
        "email": "uat.comptable@ergon.local",
        "first_name": "Miora",
        "last_name": "Comptabilite",
        "company_roles": ("accountant",),
        "group_roles": ("cashbox_supervisor",),
        "scope_summary": "Factures, encaissements, remboursements, caisse supervisée, rapports financiers et paie.",
    },
    {
        "profile": "Logistique",
        "username": "uat_logistique",
        "email": "uat.logistique@ergon.local",
        "first_name": "Hery",
        "last_name": "Logistique",
        "company_roles": ("storekeeper",),
        "group_roles": (),
        "scope_summary": "Catalogue/stock, préparations, sorties, retours, casse/perte, BL/BR (sans accès facturation/paiements — #1018).",
    },
)


def _require_isolated_uat_guard() -> None:
    if os.environ.get("ERGON_UAT_ISOLATED") != "1":
        raise SystemExit("ERROR: ERGON_UAT_ISOLATED=1 is required to execute UAT bootstrap.")
    db_name = os.environ.get("POSTGRES_DB", "")
    if db_name != "ergon_uat_erp":
        raise SystemExit(f"ERROR: refusing to run outside isolated DB 'ergon_uat_erp' (got {db_name!r}).")


def _generate_password() -> str:
    # Strong synthetic UAT password satisfying Django password validators without special shell chars.
    return f"ErgonUat-{secrets.token_urlsafe(12)}-2026"


def _bootstrap_migrator(credentials_path: Path) -> None:
    import django

    django.setup()

    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.core.management import call_command
    from django.db import connection, transaction
    from django.test import override_settings

    from apps.identity.models import ApplicationRole, UserRoleAssignment

    app_role = os.environ["ERGON_UAT_POSTGRES_APP_USER"]
    app_password = os.environ["ERGON_UAT_POSTGRES_APP_PASSWORD"]
    schema = os.environ.get("TITANSIGN_SCHEMA", "titansign")

    if not app_role.replace("_", "").isalnum():
        raise SystemExit("ERROR: invalid ERGON_UAT_POSTGRES_APP_USER identifier.")

    # 1. Standard ERP migrations in public schema (TitanSignSchemaRouter isolates signatures).
    call_command("migrate", "--noinput", verbosity=0)

    # 2. Create/update restricted non-superuser PostgreSQL runtime role distinct from migrator.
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
        cur.execute(f'GRANT USAGE ON SCHEMA public TO "{app_role}"')
        cur.execute(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{app_role}"'
        )
        cur.execute(
            f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{app_role}"'
        )
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND (tablename LIKE 'signatures_%' OR tablename LIKE 'titansign_%')")
        leaked = cur.fetchall()
        if leaked:
            raise SystemExit(f"ERROR: TitanSign tables leaked into public schema: {leaked}")

    # 3. Dedicated TitanSign migrations (0001..0006) + least-privilege grants for runtime role.
    call_command(
        "migrate_titansign",
        schema=schema,
        create_schema=True,
        runtime_role=app_role,
        apply_grants=True,
        verbosity=0,
    )

    # 4. Sync canonical ERP company role catalog & seed synthetic domain data (isolated UAT only).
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

    # 5. Provision 4 distinct synthetic UAT tester accounts (never Django superuser/staff).
    User = get_user_model()
    generated_rows: list[tuple[str, str, str, str]] = []
    need_credentials_file = not credentials_path.exists()

    with transaction.atomic():
        for spec in UAT_ACCOUNTS:
            username = str(spec["username"])
            user, created = User.objects.get_or_create(
                username=username,
                defaults={
                    "email": str(spec["email"]),
                    "first_name": str(spec["first_name"]),
                    "last_name": str(spec["last_name"]),
                    "is_active": True,
                    "is_staff": False,
                    "is_superuser": False,
                },
            )
            if created or need_credentials_file:
                pwd = _generate_password()
                user.set_password(pwd)
                user.is_active = True
                user.is_staff = False
                user.is_superuser = False
                user.save()
                generated_rows.append(
                    (
                        str(spec["profile"]),
                        username,
                        pwd,
                        str(spec["scope_summary"]),
                    )
                )

            # Assign canonical ApplicationRole(s) and Group(s) strictly per profile.
            for slug in spec["company_roles"]:
                role_obj = ApplicationRole.objects.get(slug=slug)
                UserRoleAssignment.objects.get_or_create(
                    user=user,
                    role=role_obj,
                    revoked_at__isnull=True,
                    defaults={"assigned_by": None},
                )
            for group_name in spec["group_roles"]:
                grp, _ = Group.objects.get_or_create(name=group_name)
                user.groups.add(grp)

    if generated_rows:
        credentials_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(credentials_path.parent, stat.S_IRWXU)
        lines = [
            "# Identifiants synthétiques privés — Environnement UAT isolé ERP Ergon",
            "# NE JAMAIS COMMITER, PARTAGER DANS UN LOG OU RÉUTILISER EN PRODUCTION.",
            "",
        ]
        for profile, username, pwd, scope in generated_rows:
            lines.append(f"[{profile}]")
            lines.append(f"  Identifiant : {username}")
            lines.append(f"  Mot de passe : {pwd}")
            lines.append(f"  Périmètre   : {scope}")
            lines.append("")
        # Atomic write with 0600 permissions before writing secret content.
        fd = os.open(
            str(credentials_path),
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            stat.S_IRUSR | stat.S_IWUSR,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        os.chmod(credentials_path, stat.S_IRUSR | stat.S_IWUSR)

    # Re-ensure DML grants on any tables/sequences created during seed.
    with connection.cursor() as cur:
        cur.execute(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{app_role}"'
        )
        cur.execute(
            f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{app_role}"'
        )

    print("UAT_BOOTSTRAP_MIGRATOR_OK")


def _verify_runtime_role() -> None:
    import django

    django.setup()

    from django.db import connection
    from apps.signatures.evidence_guards import require_evidence_runtime_privileges
    from apps.signatures.provisioning import require_operational_runtime_ready

    schema = os.environ.get("TITANSIGN_SCHEMA", "titansign")
    expected_role = os.environ["POSTGRES_USER"]

    with connection.cursor() as cur:
        cur.execute("SELECT current_user, usesuper FROM pg_user WHERE usename = current_user")
        current_user, is_super = cur.fetchone()
        if current_user != expected_role:
            raise SystemExit(
                f"ERROR: expected runtime DB user {expected_role!r}, connected as {current_user!r}"
            )
        if is_super:
            raise SystemExit("ERROR: Django UAT runtime MUST NOT connect as PostgreSQL superuser.")
        cur.execute("SELECT count(*) FROM public.auth_user WHERE username LIKE 'uat_%'")
        uat_user_count = cur.fetchone()[0]
        if uat_user_count < 4:
            raise SystemExit(f"ERROR: expected 4 UAT accounts, found {uat_user_count}")
        require_evidence_runtime_privileges(cur, schema=schema, runtime_role=current_user)
        require_operational_runtime_ready(cur, schema=schema, require_paper_scan=True)
    print(f"UAT_RUNTIME_ROLE_VERIFIED_OK role={current_user} superuser=False schema={schema} uat_users={uat_user_count}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ergon isolated UAT bootstrap & runtime verifier")
    parser.add_argument(
        "--mode",
        choices=("bootstrap", "verify-runtime"),
        required=True,
    )
    parser.add_argument(
        "--credentials-file",
        default="",
        help="Private chmod 0600 file outside Git where synthetic UAT credentials are stored.",
    )
    args = parser.parse_args()
    _require_isolated_uat_guard()

    if args.mode == "bootstrap":
        if not args.credentials_file:
            raise SystemExit("ERROR: --credentials-file is required in bootstrap mode.")
        _bootstrap_migrator(Path(args.credentials_file))
    else:
        _verify_runtime_role()


if __name__ == "__main__":
    main()
