#!/usr/bin/env python3
"""Private collective reception bootstrap, runtime verification, restore verification, and tester creation.

Strictly reserved for isolated collective reception databases:
- `ergon_collective_uat` for `migrate`, `seed-initial`, `verify-runtime`, `add-tester`.
- `ergon_collective_verify_*` ONLY for `verify-restore` (NEVER touches live or production DBs!).
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import uuid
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


def _require_collective_guard(*, allow_verify_db: bool = False) -> None:
    if os.environ.get("ERGON_COLLECTIVE_ISOLATED") != "1":
        raise SystemExit("ERROR: ERGON_COLLECTIVE_ISOLATED=1 is required.")
    db_name = os.environ.get("POSTGRES_DB", "")
    if allow_verify_db:
        if not db_name.startswith("ergon_collective_verify_"):
            raise SystemExit(
                f"ERROR: verify-restore MUST run ONLY against temporary DB 'ergon_collective_verify_*' (got {db_name!r})."
            )
        return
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


def _verify_restore(restored_media_dir: Path) -> None:
    """COL-F02 end-to-end verification inside temporary DB + isolated restored media."""
    manifest = _read_stdin_json()

    import django

    django.setup()

    from django.contrib.auth import get_user_model
    from django.db import connection

    from apps.identity.models import UserRoleAssignment
    from apps.signatures.challenge import ChallengeScope
    from apps.signatures.evidence import EvidenceReference
    from apps.signatures.evidence_crypto import (
        EncryptedEvidence,
        EvidenceBinding,
        decrypt_evidence,
    )
    from apps.signatures.local_keyring import build_runtime_evidence_key_provider

    schema = _validate_sql_identifier(
        os.environ.get("TITANSIGN_SCHEMA", "titansign"), "TITANSIGN_SCHEMA"
    )
    tenant_id = os.environ["TITANSIGN_SINGLE_TENANT_ID"]

    # 1. Verify DB table counts match MANIFEST.env
    with connection.cursor() as cur:
        cur.execute("SELECT count(*) FROM auth_user")
        c_users = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM reservations_reservationdraft")
        c_res = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM hahitantsoa_hahitantsoaeventdraft")
        c_evt = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM documents_documentinstance")
        c_doc = cur.fetchone()[0]
        cur.execute(
            "SELECT COALESCE(sum((xpath('/row/cnt/text()', query_to_xml("
            "format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), "
            "false, true, '')))[1]::text::bigint), 0) "
            "FROM information_schema.tables WHERE table_schema = %s AND table_type = 'BASE TABLE'",
            [schema],
        )
        c_ts = int(cur.fetchone()[0])

        # Verify document & attachment references exist in isolated restored media
        missing_media: list[str] = []
        checked_refs = 0
        cur.execute(
            "SELECT pdf_storage_path FROM documents_documentinstance "
            "WHERE pdf_storage_path IS NOT NULL AND pdf_storage_path <> ''"
        )
        for (rel_path,) in cur.fetchall():
            checked_refs += 1
            candidate = (restored_media_dir / str(rel_path).lstrip("/")).resolve()
            if (
                restored_media_dir.resolve() not in candidate.parents
                or not candidate.is_file()
            ):
                missing_media.append(str(rel_path))

        cur.execute(
            "SELECT storage_path FROM documents_uploadedattachment "
            "WHERE storage_path IS NOT NULL AND storage_path <> ''"
        )
        for (rel_path,) in cur.fetchall():
            checked_refs += 1
            candidate = (restored_media_dir / str(rel_path).lstrip("/")).resolve()
            if (
                restored_media_dir.resolve() not in candidate.parents
                or not candidate.is_file()
            ):
                missing_media.append(str(rel_path))

        if missing_media:
            raise SystemExit(
                f"ERROR: {len(missing_media)} document/attachment reference(s) missing in restored media: {missing_media[:5]}"
            )

        # 2. Controlled Outbox resumption readiness check
        cur.execute(
            f'SELECT state, count(*) FROM "{schema}"."titansign_finalization_outbox" GROUP BY state'
        )
        outbox_states = {str(st): int(cnt) for st, cnt in cur.fetchall()}

        # 3. Historical TitanSign DB evidence envelopes decryption check
        provider = build_runtime_evidence_key_provider()
        active_key = provider.active_key(tenant_id)
        cur.execute(
            f'SELECT e.id, e.key_ref, e.nonce, e.wrapped_key, e.ciphertext, '
            f'e.manifest_sha256, e.artifact_sha256, e.artifact_size, '
            f'e.receipt_fingerprint, e.consent_sha256, '
            f's.id, r.tenant_id, r.id, r.revision_id, p.id, s.provider, '
            f's.capabilities_sha256, r.document_sha256 '
            f'FROM "{schema}"."signatures_signatureevidenceenvelope" e '
            f'JOIN "{schema}"."signatures_signaturesession" s ON s.id = e.session_id '
            f'JOIN "{schema}"."signatures_signatureparticipant" p ON p.id = s.participant_id '
            f'JOIN "{schema}"."signatures_signaturerequest" r ON r.id = p.request_id'
        )
        db_envelopes = cur.fetchall()
        decrypted_db_envelopes = 0
        for row in db_envelopes:
            (
                ev_id,
                key_ref,
                nonce,
                wrapped_key,
                ciphertext,
                manifest_sha,
                art_sha,
                art_size,
                receipt_fp,
                consent_sha,
                sess_id,
                req_tid,
                req_id,
                rev_id,
                part_id,
                prov_name,
                cap_sha,
                doc_sha,
            ) = row
            sk = provider.historical_key(str(req_tid), str(key_ref))
            scope = ChallengeScope(
                session_id=uuid.UUID(str(sess_id)),
                tenant_id=str(req_tid),
                request_id=str(req_id),
                revision_id=str(rev_id),
                participant_id=str(part_id),
                provider=str(prov_name),
                capabilities_sha256=str(cap_sha),
                document_sha256=str(doc_sha),
            )
            ref = EvidenceReference(
                evidence_id=uuid.UUID(str(ev_id)),
                artifact_sha256=str(art_sha),
                artifact_size=int(art_size),
            )
            binding = EvidenceBinding(
                scope=scope,
                reference=ref,
                receipt_fingerprint=str(receipt_fp),
                consent_sha256=str(consent_sha),
                manifest_sha256=str(manifest_sha),
            )
            env = EncryptedEvidence(
                version="titansign-envelope-v1",
                key_ref=str(key_ref),
                nonce=bytes(nonce),
                wrapped_key=bytes(wrapped_key),
                ciphertext=bytes(ciphertext),
            )
            plain = decrypt_evidence(
                binding=binding,
                envelope=env,
                expected_key_ref=str(key_ref),
                wrapping_key=sk.material,
            )
            if hashlib.sha256(plain).hexdigest() != str(art_sha):
                raise SystemExit(f"ERROR: decrypted DB evidence digest mismatch for {ev_id}")
            decrypted_db_envelopes += 1

    # Also decrypt any restored media `.titansign-envelope.json` proof files if present
    decrypted_media_envelopes = 0
    for env_file in sorted(restored_media_dir.rglob("*.titansign-envelope.json")):
        d = json.loads(env_file.read_text(encoding="utf-8"))
        sk = provider.historical_key(tenant_id, d["key_ref"])
        scope = ChallengeScope(
            session_id=uuid.UUID(d["session_id"]),
            tenant_id=tenant_id,
            request_id=d["request_id"],
            revision_id=d["revision_id"],
            participant_id=d["participant_id"],
            provider=d["provider"],
            capabilities_sha256=d["capabilities_sha256"],
            document_sha256=d["document_sha256"],
        )
        ref = EvidenceReference(
            evidence_id=uuid.UUID(d["evidence_id"]),
            artifact_sha256=d["artifact_sha256"],
            artifact_size=int(d["artifact_size"]),
        )
        binding = EvidenceBinding(
            scope=scope,
            reference=ref,
            receipt_fingerprint=d["receipt_fingerprint"],
            consent_sha256=d["consent_sha256"],
            manifest_sha256=d["manifest_sha256"],
        )
        env = EncryptedEvidence(
            version=d["version"],
            key_ref=d["key_ref"],
            nonce=base64.b64decode(d["nonce_b64"]),
            wrapped_key=base64.b64decode(d["wrapped_key_b64"]),
            ciphertext=base64.b64decode(d["ciphertext_b64"]),
        )
        plain = decrypt_evidence(
            binding=binding,
            envelope=env,
            expected_key_ref=d["key_ref"],
            wrapping_key=sk.material,
        )
        if hashlib.sha256(plain).hexdigest() != d["artifact_sha256"]:
            raise SystemExit(f"ERROR: decrypted media evidence digest mismatch for {env_file}")
        decrypted_media_envelopes += 1

    # Compare counts vs MANIFEST.env
    expected_map = {
        "COUNT_USERS": c_users,
        "COUNT_RESERVATIONS": c_res,
        "COUNT_EVENTS": c_evt,
        "COUNT_DOCUMENTS": c_doc,
        "COUNT_TITANSIGN_ROWS": c_ts,
    }
    for k, actual in expected_map.items():
        if k in manifest and actual < int(manifest[k]):
            raise SystemExit(f"ERROR: restored {k}={actual} < manifest {manifest[k]}")

    # 4. Verify baseline accounts & RBAC permission preservation
    User = get_user_model()
    dir_user = User.objects.filter(username="recette_direction", is_active=True).first()
    log_user = User.objects.filter(username="recette_logistique", is_active=True).first()
    sr_user = User.objects.filter(username="recette_sans_role", is_active=True).first()
    if dir_user is not None:
        has_owner = UserRoleAssignment.objects.filter(
            user=dir_user, role__slug="owner_manager", is_active=True, revoked_at__isnull=True
        ).exists()
        if not has_owner:
            raise SystemExit("ERROR: recette_direction lost owner_manager role on restore.")
    if log_user is not None:
        has_sk = UserRoleAssignment.objects.filter(
            user=log_user, role__slug="storekeeper", is_active=True, revoked_at__isnull=True
        ).exists()
        if not has_sk:
            raise SystemExit("ERROR: recette_logistique lost storekeeper role on restore.")
    if sr_user is not None:
        sr_roles = UserRoleAssignment.objects.filter(
            user=sr_user, is_active=True, revoked_at__isnull=True
        ).count()
        if sr_roles != 0 or sr_user.groups.count() != 0:
            raise SystemExit("ERROR: recette_sans_role gained unexpected permissions on restore.")

    print(
        "COLLECTIVE_RESTORE_VERIFIED_OK "
        f"users={c_users} reservations={c_res} events={c_evt} documents={c_doc} "
        f"titansign_rows={c_ts} doc_refs_checked={checked_refs} "
        f"active_key_ref={active_key.key_ref} "
        f"decrypted_db_envelopes={decrypted_db_envelopes} "
        f"decrypted_media_envelopes={decrypted_media_envelopes} "
        f"outbox_states={json.dumps(outbox_states, sort_keys=True)}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Ergon private collective reception bootstrap")
    parser.add_argument(
        "--mode",
        choices=("migrate", "seed-initial", "verify-runtime", "add-tester", "verify-restore"),
        required=True,
    )
    parser.add_argument("--username", default="")
    parser.add_argument("--email", default="")
    parser.add_argument("--first-name", default="")
    parser.add_argument("--last-name", default="")
    parser.add_argument("--role", default="commercial")
    parser.add_argument("--restored-media-dir", default="/var/lib/ergon/restored-media")
    args = parser.parse_args()
    _require_collective_guard(allow_verify_db=(args.mode == "verify-restore"))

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
    elif args.mode == "verify-restore":
        _verify_restore(Path(args.restored_media_dir))
    else:
        _verify_runtime_role()


if __name__ == "__main__":
    main()
