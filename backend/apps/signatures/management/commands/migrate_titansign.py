"""Apply TitanSign migrations (0001..0006) in its dedicated PostgreSQL schema.

Isolates `django_migrations` inside `TITANSIGN_SCHEMA` so `public.django_migrations`
is never polluted, preserves all `require_dedicated_schema` checks, and optionally
prints or applies least-privilege runtime role grants.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.migrations.executor import MigrationExecutor

from apps.signatures.evidence_guards import evidence_runtime_grant_statements
from apps.signatures.provisioning import operational_runtime_grant_statements

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_WORKFLOW_CORE_TABLES = (
    "signatures_signaturerequest",
    "signatures_signatureparticipant",
    "signatures_signaturesession",
    "signatures_signaturerequestpolicy",
)


def _validated_identifier(value: str, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not _IDENTIFIER.fullmatch(value)
        or value in {"public", "information_schema"}
        or value.startswith("pg_")
    ):
        raise CommandError(f"Invalid PostgreSQL {label}: {value!r}")
    return value


def build_titansign_runtime_grants(
    schema: str, runtime_role: str, *, include_remote_signing: bool = False
) -> tuple[str, ...]:
    """Combine evidence, operational, and workflow least-privilege grants."""
    s = _validated_identifier(schema, label="schema")
    r = _validated_identifier(runtime_role, label="runtime role")
    grants = [
        *evidence_runtime_grant_statements(s, r),
        *operational_runtime_grant_statements(
            s, r, include_paper_scan=True, include_remote_signing=include_remote_signing
        ),
    ]
    for table in _WORKFLOW_CORE_TABLES:
        qualified = f'"{s}"."{table}"'
        grants.append(f'REVOKE ALL PRIVILEGES ON TABLE {qualified} FROM PUBLIC, "{r}"')
        grants.append(f'GRANT SELECT, INSERT ON TABLE {qualified} TO "{r}"')
        if table in {
            "signatures_signaturerequest",
            "signatures_signatureparticipant",
            "signatures_signaturesession",
        }:
            grants.append(f'GRANT UPDATE ON TABLE {qualified} TO "{r}"')
    return tuple(grants)


class Command(BaseCommand):
    help = "Run TitanSign migrations (0001..0006) inside its dedicated PostgreSQL schema."

    def add_arguments(self, parser):
        parser.add_argument(
            "--schema",
            default=None,
            help="Dedicated PostgreSQL schema (defaults to settings.TITANSIGN_SCHEMA).",
        )
        parser.add_argument(
            "--database",
            default="default",
            help="Database alias (defaults to 'default').",
        )
        parser.add_argument(
            "--create-schema",
            action="store_true",
            help="Create the dedicated schema if it does not already exist.",
        )
        parser.add_argument(
            "--runtime-role",
            default=None,
            help="Non-superuser PostgreSQL runtime role for least-privilege grants.",
        )
        parser.add_argument(
            "--print-grants",
            action="store_true",
            help="Print least-privilege SQL grants without executing them.",
        )
        parser.add_argument(
            "--apply-grants",
            action="store_true",
            help="Execute least-privilege SQL grants for --runtime-role after migration.",
        )
        parser.add_argument(
            "--target",
            default="0006_paper_scan_submission",
            help="Target migration in signatures (default: 0006_paper_scan_submission).",
        )

    def handle(self, *args, **options):
        schema = _validated_identifier(
            options["schema"] or getattr(settings, "TITANSIGN_SCHEMA", ""),
            label="schema",
        )
        alias = options["database"]
        conn = connections[alias]
        if conn.vendor != "postgresql":
            raise CommandError("TitanSign dedicated schema migrations require PostgreSQL.")

        previous_schema = getattr(settings, "TITANSIGN_SCHEMA", None)
        settings.TITANSIGN_SCHEMA = schema
        try:
            with conn.cursor() as cursor:
                if options["create_schema"]:
                    cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                cursor.execute(f'SET search_path TO "{schema}"')
            executor = MigrationExecutor(conn)
            executor.loader.build_graph()
            target = [("signatures", options["target"])]
            plan = executor.migration_plan(target)
            if any(backwards for _, backwards in plan):
                raise CommandError("TitanSign schema migrations are forward-only.")
            if plan:
                self.stdout.write(
                    f"Applying {len(plan)} TitanSign migration(s) in schema '{schema}'..."
                )
                executor.migrate(target)
            else:
                self.stdout.write(
                    f"TitanSign schema '{schema}' is already up to date ({options['target']})."
                )

            runtime_role = options["runtime_role"]
            if runtime_role:
                statements = build_titansign_runtime_grants(
                    schema,
                    runtime_role,
                    include_remote_signing=options["target"]
                    == "0007_remote_invitation_and_attempts",
                )
                if options["print_grants"]:
                    for stmt in statements:
                        self.stdout.write(f"{stmt};")
                if options["apply_grants"]:
                    with conn.cursor() as cursor:
                        for stmt in statements:
                            cursor.execute(stmt)
                    self.stdout.write(
                        f"Applied {len(statements)} least-privilege grants for '{runtime_role}'."
                    )
        finally:
            settings.TITANSIGN_SCHEMA = previous_schema
            with conn.cursor() as cursor:
                cursor.execute("SET search_path TO public")
