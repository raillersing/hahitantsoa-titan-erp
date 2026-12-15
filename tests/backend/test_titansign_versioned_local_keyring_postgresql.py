"""Qualification of TitanSign versioned local keyring (LOT D — 15 proofs).

Uses exclusively synthetic keys. Zero external KMS calls. Zero production keys.
Verifies:
1.  V1 evidence creation (`ergon_local_v1`).
2.  V1 evidence decryption.
3.  Activation of V2 (`ergon_local_v2`) for new proofs.
4.  Preservation of V1 in `DECRYPT_ONLY`.
5.  V2 evidence creation (`ergon_local_v2`).
6.  Reading/decrypting both V1 and V2 proofs with the rotated keyring.
7.  Refusal of new writes using V1 (`DECRYPT_ONLY`) and server-only key selection.
8.  Refusal of unknown key references.
9.  Refusal of incorrect key seed / revoked key / ambiguous or invalid configs.
10. Restart (fresh provider instantiation from persisted JSON config) preserving versions.
11. Encrypted escrow backup & restore of the multi-version keyring.
12. Historical V1 & V2 proof verification after escrow restore.
13. Zero modification of append-only PostgreSQL rows (`xmin` + trigger refusal on UPDATE/DELETE).
14. Concurrency during controlled V1 -> V2 key transition (zero corruption, zero deadlock).
15. Idempotent resume of in-flight signature operations spanning a V1 -> V2 rotation
    (operator staged under V1, client staged & finalized under V2, idempotent replay).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from django.test import override_settings

from apps.signatures.challenge import ChallengeScope
from apps.signatures.evidence import EvidenceReference, evidence_manifest_fingerprint
from apps.signatures.evidence_crypto import EvidenceBinding
from apps.signatures.evidence_keys import (
    KeyState,
    decrypt_with_provider,
    encrypt_with_provider,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.local_keyring import (
    VersionedLocalEvidenceKeyProvider,
    build_runtime_evidence_key_provider,
)

SEED_V1 = "synthetic-v1-seed-material-for-unit-tests-only-0123456789abcdef"
SEED_V2 = "synthetic-v2-seed-material-for-unit-tests-only-fedcba9876543210"
SEED_WRONG = "synthetic-wrong-seed-material-for-unit-tests-only-aaaaaaaaaaaa"
TENANT_A = "11111111-1111-4111-8111-111111111111"
TENANT_B = "22222222-2222-4222-8222-222222222222"


def _make_binding(artifact: bytes, *, tenant_id: str = TENANT_A) -> EvidenceBinding:
    scope = ChallengeScope(
        session_id=uuid4(),
        tenant_id=tenant_id,
        request_id=str(uuid4()),
        revision_id=str(uuid4()),
        participant_id=str(uuid4()),
        provider="native_web",
        capabilities_sha256="a" * 64,
        document_sha256="b" * 64,
    )
    ref = EvidenceReference(
        evidence_id=uuid4(),
        artifact_sha256=hashlib.sha256(artifact).hexdigest(),
        artifact_size=len(artifact),
    )
    manifest = evidence_manifest_fingerprint(
        scope=scope,
        reference=ref,
        receipt_fingerprint="c" * 64,
        consent_sha256="d" * 64,
    )
    return EvidenceBinding(
        scope=scope,
        reference=ref,
        receipt_fingerprint="c" * 64,
        consent_sha256="d" * 64,
        manifest_sha256=manifest,
    )


def _encrypt_escrow_payload(payload_bytes: bytes, passphrase: str) -> tuple[bytes, str]:
    """Synthetic offline escrow encryption via openssl AES-256-CBC PBKDF2 (zero prod secrets)."""
    with tempfile.TemporaryDirectory() as tmp:
        in_path = Path(tmp) / "keyring.json"
        out_path = Path(tmp) / "keyring.json.enc"
        in_path.write_bytes(payload_bytes)
        subprocess.run(
            [
                "openssl",
                "enc",
                "-aes-256-cbc",
                "-pbkdf2",
                "-iter",
                "200000",
                "-salt",
                "-in",
                str(in_path),
                "-out",
                str(out_path),
                "-pass",
                "env:SYNTH_ESCROW_PASS",
            ],
            check=True,
            env={**os.environ, "SYNTH_ESCROW_PASS": passphrase},
        )
        ciphertext = out_path.read_bytes()
        return ciphertext, hashlib.sha256(ciphertext).hexdigest()


def _decrypt_escrow_payload(ciphertext: bytes, expected_sha256: str, passphrase: str) -> bytes:
    assert hashlib.sha256(ciphertext).hexdigest() == expected_sha256
    with tempfile.TemporaryDirectory() as tmp:
        in_path = Path(tmp) / "keyring.json.enc"
        out_path = Path(tmp) / "keyring.json"
        in_path.write_bytes(ciphertext)
        subprocess.run(
            [
                "openssl",
                "enc",
                "-d",
                "-aes-256-cbc",
                "-pbkdf2",
                "-iter",
                "200000",
                "-in",
                str(in_path),
                "-out",
                str(out_path),
                "-pass",
                "env:SYNTH_ESCROW_PASS",
            ],
            check=True,
            env={**os.environ, "SYNTH_ESCROW_PASS": passphrase},
        )
        return out_path.read_bytes()


def test_versioned_keyring_proofs_1_to_12_unit_and_escrow():
    """Proofs 1–12: V1->V2 rotation, DECRYPT_ONLY refusal for writes, fail-closed configs,
    tenant separation, restart persistence, and encrypted escrow backup/restore."""
    # Proof 1 & 2: Legacy single-seed creates ergon_local_v1 and decrypts cleanly.
    with override_settings(
        TITANSIGN_EVIDENCE_WRAPPING_KEY=SEED_V1,
        TITANSIGN_EVIDENCE_KEYRING_JSON="",
        TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="",
    ):
        provider_v1 = build_runtime_evidence_key_provider()
        assert provider_v1.active_key_ref == "ergon_local_v1"
        assert SEED_V1 not in repr(provider_v1)

        art_v1 = b"synthetic-evidence-payload-v1-document-A"
        bind_v1 = _make_binding(art_v1, tenant_id=TENANT_A)
        env_v1 = encrypt_with_provider(provider=provider_v1, binding=bind_v1, artifact=art_v1)
        assert env_v1.key_ref == "ergon_local_v1"
        assert (
            decrypt_with_provider(
                provider=provider_v1,
                binding=bind_v1,
                envelope=env_v1,
                expected_key_ref="ergon_local_v1",
            )
            == art_v1
        )

    # Proof 3, 4, 5, 6: Activate V2 while preserving V1 as DECRYPT_ONLY; create V2; read both.
    rotated_json = json.dumps(
        {
            "ergon_local_v1": {"state": "decrypt_only", "seed": SEED_V1},
            "ergon_local_v2": {"state": "active", "seed": SEED_V2},
        },
        sort_keys=True,
    )
    with override_settings(
        TITANSIGN_EVIDENCE_WRAPPING_KEY="",
        TITANSIGN_EVIDENCE_KEYRING_JSON=rotated_json,
        TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="ergon_local_v2",
    ):
        provider_v2 = build_runtime_evidence_key_provider()
        assert provider_v2.active_key_ref == "ergon_local_v2"
        assert SEED_V1 not in repr(provider_v2)
        assert SEED_V2 not in repr(provider_v2)

        art_v2 = b"synthetic-evidence-payload-v2-document-B"
        bind_v2 = _make_binding(art_v2, tenant_id=TENANT_A)
        env_v2 = encrypt_with_provider(provider=provider_v2, binding=bind_v2, artifact=art_v2)
        assert env_v2.key_ref == "ergon_local_v2"

        # Both V1 (legacy single-seed encrypted) and V2 decrypt seamlessly.
        assert (
            decrypt_with_provider(
                provider=provider_v2,
                binding=bind_v1,
                envelope=env_v1,
                expected_key_ref="ergon_local_v1",
            )
            == art_v1
        )
        assert (
            decrypt_with_provider(
                provider=provider_v2,
                binding=bind_v2,
                envelope=env_v2,
                expected_key_ref="ergon_local_v2",
            )
            == art_v2
        )

        # Tenant separation: decrypting TENANT_A envelope under TENANT_B binding fails closed.
        cross_tenant_binding = replace(
            bind_v1,
            scope=replace(bind_v1.scope, tenant_id=TENANT_B),
        )
        with pytest.raises(SignatureLifecycleError):
            decrypt_with_provider(
                provider=provider_v2,
                binding=cross_tenant_binding,
                envelope=env_v1,
                expected_key_ref="ergon_local_v1",
            )

        # Proof 7: V1 is DECRYPT_ONLY — server always encrypts with V2, never V1.
        assert provider_v2.active_key(TENANT_A).key_ref == "ergon_local_v2"
        assert provider_v2.historical_key(TENANT_A, "ergon_local_v1").state is KeyState.DECRYPT_ONLY

        class _ForcedOldKeyProvider:
            def active_key(self, tenant_id: str):
                return provider_v2.historical_key(tenant_id, "ergon_local_v1")

            def historical_key(self, tenant_id: str, key_ref: str):
                return provider_v2.historical_key(tenant_id, key_ref)

        with pytest.raises(SignatureLifecycleError, match="signature_evidence_key_unavailable"):
            encrypt_with_provider(
                provider=_ForcedOldKeyProvider(),
                binding=bind_v2,
                artifact=art_v2,
            )

        # Proof 8: Unknown key_ref refused fail-closed.
        with pytest.raises(SignatureLifecycleError, match="signature_evidence_key_unavailable"):
            provider_v2.historical_key(TENANT_A, "ergon_local_v999")
        with pytest.raises(SignatureLifecycleError, match="signature_evidence_key_unavailable"):
            decrypt_with_provider(
                provider=provider_v2,
                binding=bind_v1,
                envelope=replace(env_v1, key_ref="ergon_local_v999"),
                expected_key_ref="ergon_local_v999",
            )

    # Proof 9: Wrong seed fails decryption; revoked key refused.
    wrong_seed_provider = VersionedLocalEvidenceKeyProvider.from_raw_mapping(
        {
            "ergon_local_v1": {"state": "decrypt_only", "seed": SEED_WRONG},
            "ergon_local_v2": {"state": "active", "seed": SEED_V2},
        }
    )
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_integrity_failed"):
        decrypt_with_provider(
            provider=wrong_seed_provider,
            binding=bind_v1,
            envelope=env_v1,
            expected_key_ref="ergon_local_v1",
        )

    revoked_provider = VersionedLocalEvidenceKeyProvider.from_raw_mapping(
        {
            "ergon_local_v1": {"state": "revoked", "seed": SEED_V1},
            "ergon_local_v2": {"state": "active", "seed": SEED_V2},
        }
    )
    with pytest.raises(SignatureLifecycleError, match="signature_evidence_key_unavailable"):
        decrypt_with_provider(
            provider=revoked_provider,
            binding=bind_v1,
            envelope=env_v1,
            expected_key_ref="ergon_local_v1",
        )
    # V2 remains readable & writable even when V1 is marked revoked.
    assert (
        decrypt_with_provider(
            provider=revoked_provider,
            binding=bind_v2,
            envelope=env_v2,
            expected_key_ref="ergon_local_v2",
        )
        == art_v2
    )

    # Proof 10: Fresh restart instantiation from persisted JSON preserves all versions.
    restarted_provider = VersionedLocalEvidenceKeyProvider.from_json(
        rotated_json, expected_active_key_ref="ergon_local_v2"
    )
    assert restarted_provider.configured_key_refs == ("ergon_local_v1", "ergon_local_v2")
    assert (
        decrypt_with_provider(
            provider=restarted_provider,
            binding=bind_v1,
            envelope=env_v1,
            expected_key_ref="ergon_local_v1",
        )
        == art_v1
    )
    assert (
        decrypt_with_provider(
            provider=restarted_provider,
            binding=bind_v2,
            envelope=env_v2,
            expected_key_ref="ergon_local_v2",
        )
        == art_v2
    )

    # Proof 11 & 12: Encrypted offline escrow backup, restore, and historical verification.
    escrow_pass = "synthetic-escrow-passphrase-2026-only"
    escrow_blob, escrow_sha = _encrypt_escrow_payload(rotated_json.encode("utf-8"), escrow_pass)
    restored_json = _decrypt_escrow_payload(escrow_blob, escrow_sha, escrow_pass).decode("utf-8")
    restored_provider = VersionedLocalEvidenceKeyProvider.from_json(
        restored_json, expected_active_key_ref="ergon_local_v2"
    )
    assert (
        decrypt_with_provider(
            provider=restored_provider,
            binding=bind_v1,
            envelope=env_v1,
            expected_key_ref="ergon_local_v1",
        )
        == art_v1
    )
    assert (
        decrypt_with_provider(
            provider=restored_provider,
            binding=bind_v2,
            envelope=env_v2,
            expected_key_ref="ergon_local_v2",
        )
        == art_v2
    )


@pytest.mark.parametrize(
    "settings_kwargs",
    [
        # Neither keyring nor single seed configured
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": "",
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Ambiguous dual config (both KEYRING_JSON and legacy WRAPPING_KEY set)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": SEED_V1,
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {"ergon_local_v1": {"state": "active", "seed": SEED_V1}}
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Zero active keys (only decrypt_only)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {"ergon_local_v1": {"state": "decrypt_only", "seed": SEED_V1}}
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Two active keys simultaneously (ambiguous)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {
                    "ergon_local_v1": {"state": "active", "seed": SEED_V1},
                    "ergon_local_v2": {"state": "active", "seed": SEED_V2},
                }
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Duplicate seed across two different key_refs
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {
                    "ergon_local_v1": {"state": "decrypt_only", "seed": SEED_V1},
                    "ergon_local_v2": {"state": "active", "seed": SEED_V1},
                }
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Mismatched expected ACTIVE_KEY_REF
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {
                    "ergon_local_v1": {"state": "decrypt_only", "seed": SEED_V1},
                    "ergon_local_v2": {"state": "active", "seed": SEED_V2},
                }
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "ergon_local_v1",
        },
        # Short seed (< 32 chars)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {"ergon_local_v1": {"state": "active", "seed": "too-short"}}
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Invalid key_ref path traversal
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {"../escape": {"state": "active", "seed": SEED_V1}}
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Unknown state string
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {"ergon_local_v1": {"state": "pending", "seed": SEED_V1}}
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Malformed JSON
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": "{not-valid-json",
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Unexpected extra fields in entry spec
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {"ergon_local_v1": {"state": "active", "seed": SEED_V1, "extra": True}}
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Single-seed mode with mismatched ACTIVE_KEY_REF (must NOT derive v2 from v1 seed!)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": SEED_V1,
            "TITANSIGN_EVIDENCE_KEYRING_JSON": "",
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "ergon_local_v2",
        },
        # Duplicate JSON key in KEYRING_JSON (state overwrite attack)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": (
                '{"ergon_local_v1":{"state":"revoked","state":"active","seed":"' + SEED_V1 + '"}}'
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Duplicate seed with whitespace padding across two key_refs
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": "",
            "TITANSIGN_EVIDENCE_KEYRING_JSON": json.dumps(
                {
                    "ergon_local_v1": {"state": "decrypt_only", "seed": SEED_V1},
                    "ergon_local_v2": {"state": "active", "seed": f" {SEED_V1}\n"},
                }
            ),
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Invalid non-string/non-mapping type for KEYRING_JSON must fail closed (never fall through)
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": SEED_V1,
            "TITANSIGN_EVIDENCE_KEYRING_JSON": ["not-a-dict"],
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": "",
        },
        # Invalid non-string type for ACTIVE_KEY_REF (e.g. False) must fail closed
        {
            "TITANSIGN_EVIDENCE_WRAPPING_KEY": SEED_V1,
            "TITANSIGN_EVIDENCE_KEYRING_JSON": "",
            "TITANSIGN_EVIDENCE_ACTIVE_KEY_REF": False,
        },
    ],
)
def test_versioned_keyring_fail_closed_invalid_configs(settings_kwargs):
    """Proof 9 (extended): Every ambiguous or invalid configuration fails closed."""
    with override_settings(**settings_kwargs):
        with pytest.raises(SignatureLifecycleError, match="signature_evidence_key_unavailable"):
            build_runtime_evidence_key_provider()


def test_versioned_keyring_proofs_13_14_15_postgresql_append_only_concurrency_and_inflight_resume():
    """Proofs 13, 14, 15 on real PostgreSQL with append-only triggers:
    - Proof 13: Append-only rows never mutated (`xmin` unchanged, UPDATE/DELETE blocked by trigger).
    - Proof 14: Concurrent reads/writes across a controlled V1 -> V2 key transition (0 deadlock).
    - Proof 15: In-flight autonomous finalization spanning V1 (operator) -> V2 (client + finalize)
      with idempotent replay returning identical manifest & signed PDF checksums.
    """
    port = os.environ.get("TITANSIGN_TEST_POSTGRES_PORT", "5432")
    if (
        os.environ.get("POSTGRES_DB") != "titansign_ci_schema"
        or os.environ.get("POSTGRES_USER") != "titansign_ci"
        or os.environ.get("POSTGRES_HOST") != "localhost"
        or not port.isascii()
        or not port.isdecimal()
        or not 1 <= int(port) <= 65535
        or os.environ.get("POSTGRES_PORT") != port
    ):
        pytest.skip("Requires dedicated TitanSign CI PostgreSQL")

    script = r"""
import io
import json
import os
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / "backend"))
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

import django
from django.conf import settings
from pypdf import PdfWriter

schema = "ts_kr_" + uuid4().hex[:14]
tenant_id = uuid4()
media_dir = tempfile.mkdtemp(prefix="ergon_ts_keyring_")

settings.TITANSIGN_SCHEMA = schema
settings.TITANSIGN_SINGLE_TENANT_ID = str(tenant_id)
settings.MEDIA_ROOT = Path(media_dir)
settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
settings.ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
settings.DATABASES["default"].update(
    {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "titansign_ci_schema",
        "USER": "titansign_ci",
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "titansign_ci"),
        "HOST": "localhost",
        "PORT": os.environ["POSTGRES_PORT"],
    }
)
django.setup()

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.db import DatabaseError, close_old_connections, connection, transaction
from django.test import override_settings
from django.utils import timezone

from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft, ReservationDraftStatus
from apps.signatures.erp_runtime_gateway import (
    LazyERPCommercialSignatureGateway,
    LazyERPEmployeeCaptureGateway,
    _titansign_search_path,
    consent_for_role,
)
from apps.signatures.evidence_storage import read_staged_evidence
from apps.signatures.challenge import ChallengeScope
from apps.signatures.local_keyring import (
    VersionedLocalEvidenceKeyProvider,
    build_runtime_evidence_key_provider,
)
from apps.signatures.models import SignatureEvidenceEnvelope, SignatureParticipant

SEED_V1 = "synthetic-pg-v1-seed-material-for-keyring-test-0123456789abcdef"
SEED_V2 = "synthetic-pg-v2-seed-material-for-keyring-test-fedcba9876543210"
KEYRING_V2_JSON = json.dumps(
    {
        "ergon_local_v1": {"state": "decrypt_only", "seed": SEED_V1},
        "ergon_local_v2": {"state": "active", "seed": SEED_V2},
    },
    sort_keys=True,
)


def make_pdf(title: str) -> bytes:
    w = PdfWriter()
    w.add_blank_page(width=595, height=842)
    w.add_metadata({"/Title": title})
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def visual_body(session_id: str, doc_sha: str, dx: float = 0.0) -> bytes:
    return json.dumps(
        {
            "version": "titansign-visual-v1",
            "session_id": session_id,
            "document_sha256": doc_sha,
            "strokes": [
                [{"x": round(0.15 + dx, 3), "y": 0.3}, {"x": round(0.7 + dx, 3), "y": 0.6}]
            ],
        },
        separators=(",", ":"),
    ).encode("ascii")


def create_titan_contract_dossier(tag: str, actor):
    cust = Customer.objects.create(
        display_name=f"Client Keyring {tag}",
        email=f"kr-{tag}@ergon.local",
        phone="0340000123",
    )
    start = timezone.now() + timedelta(days=5)
    draft = ReservationDraft.objects.create(
        customer=cust,
        status=ReservationDraftStatus.DRAFT,
        start_at=start,
        end_at=start + timedelta(days=2),
        subtotal_amount=Decimal("500000.00"),
        total_amount=Decimal("500000.00"),
        created_by=actor,
    )
    pdf_bytes = make_pdf(f"Contract {tag}")
    pdf_sha = sha256(pdf_bytes).hexdigest()
    path = f"documents/keyring/{tag}-{uuid4().hex[:8]}.pdf"
    default_storage.save(path, ContentFile(pdf_bytes))
    doc = DocumentInstance.objects.create(
        business_scope="titan",
        document_type="material_contract",
        template_key="titan.material_contract.v1",
        template_version="1.0",
        template_label=f"Contract {tag}",
        template_status="active",
        template_source_kind="html",
        template_source_reference="ref",
        template_path="tpl.html",
        template_preview_path="prev.html",
        template_validated_by_client=True,
        reservation_public_reference=f"REF-KR-{tag}",
        reservation_status="draft",
        customer_display_name=cust.display_name,
        status=DocumentInstanceStatus.ISSUED,
        customer=cust,
        reservation_draft=draft,
        document_reference=f"CTR-KR-{tag}-{uuid4().hex[:6]}",
        pdf_storage_path=path,
        pdf_generated_at=timezone.now(),
        pdf_content_checksum=pdf_sha,
    )
    return draft, doc


try:
    with connection.cursor() as cur:
        cur.execute("SET search_path TO public")
        cur.execute("SELECT to_regclass('public.reservations_reservationdraft')")
        if cur.fetchone()[0] is None:
            call_command("migrate", "--noinput", verbosity=0)

    call_command(
        "migrate_titansign",
        schema=schema,
        create_schema=True,
        verbosity=0,
    )
    User = get_user_model()
    actor = User.objects.create_user(
        username=f"kr_actor_{uuid4().hex[:8]}",
        email="kr_actor@ergon.local",
        password="SyntheticPassword123!",
    )
    role_obj, _ = ApplicationRole.objects.get_or_create(
        slug=CompanyRole.OWNER_MANAGER.value,
        defaults={"name": "Owner Manager"},
    )
    UserRoleAssignment.objects.create(user=actor, role=role_obj)

    comm_gw = LazyERPCommercialSignatureGateway()
    cap_gw = LazyERPEmployeeCaptureGateway()
    op_text, op_sha = consent_for_role("operator", consent_version="v1")
    cl_text, cl_sha = consent_for_role("client", consent_version="v1")

    # =========================================================================
    # Proof 15 & Proof 13: Operator signs under V1, rotate to V2, client signs
    # under V2, finalize decrypts BOTH V1 + V2, idempotent replay returns same
    # manifest & PDF, and V1 PostgreSQL append-only row is untouched (`xmin`).
    # =========================================================================
    draft_inflight, doc_inflight = create_titan_contract_dossier("inflight", actor)

    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY=SEED_V1,
        TITANSIGN_EVIDENCE_KEYRING_JSON="",
        TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="",
    ):
        issued = comm_gw.issue_request(
            actor=actor,
            activity="titan",
            dossier_id=draft_inflight.pk,
            document_id=doc_inflight.pk,
            revision_id=None,
            event_id=None,
        )
        with _titansign_search_path(schema=schema):
            parts_by_role = {
                p.role: p.pk
                for p in SignatureParticipant.objects.filter(request_id=issued.request_id)
            }
        ch_op = cap_gw.issue(
            actor=actor,
            request_id=issued.request_id,
            participant_id=parts_by_role["operator"],
            document_sha256=issued.document_sha256,
            client_confirmation=None,
        )
        res_op = cap_gw.submit(
            actor=actor,
            session_id=ch_op.session_id,
            body=visual_body(str(ch_op.session_id), issued.document_sha256, dx=0.02),
            token=ch_op.challenge,
            idempotency_key=uuid4(),
            consent_sha256=op_sha,
        )
        assert res_op.evidence_id is not None

        # Snapshot V1 row xmin + key_ref + ciphertext BEFORE rotation
        with _titansign_search_path(schema=schema):
            with connection.cursor() as cur:
                cur.execute(
                    f'SELECT xmin::text, key_ref, encode(ciphertext, \'hex\') '
                    f'FROM "{schema}"."signatures_signatureevidenceenvelope" '
                    f'WHERE record_id = %s',
                    [ch_op.session_id],
                )
                v1_xmin_before, v1_key_ref_before, v1_ct_before = cur.fetchone()
        assert v1_key_ref_before == "ergon_local_v1"

    # Rotate runtime configuration to V2 (ACTIVE) + V1 (DECRYPT_ONLY) while request is IN-FLIGHT!
    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY="",
        TITANSIGN_EVIDENCE_KEYRING_JSON=KEYRING_V2_JSON,
        TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="ergon_local_v2",
    ):
        from apps.signatures.employee_capture_http import ALLOWED_CLIENT_SIGNER_CAPACITIES

        ch_cl = cap_gw.issue(
            actor=actor,
            request_id=issued.request_id,
            participant_id=parts_by_role["client"],
            document_sha256=issued.document_sha256,
            client_confirmation={
                "customer_id": str(draft_inflight.customer_id),
                "signer_name": "Jean Rakoto",
                "signer_capacity": sorted(ALLOWED_CLIENT_SIGNER_CAPACITIES)[0],
            },
        )
        res_cl = cap_gw.submit(
            actor=actor,
            session_id=ch_cl.session_id,
            body=visual_body(str(ch_cl.session_id), issued.document_sha256, dx=0.08),
            token=ch_cl.challenge,
            idempotency_key=uuid4(),
            consent_sha256=cl_sha,
        )
        assert res_cl.evidence_id is not None
        assert res_cl.finalization is not None
        assert res_cl.finalization.projection_status == "projected"

        # Proof 15: Idempotent replay of finalize_request returns exact same manifest & PDF!
        replay_dto = comm_gw.finalize_request(actor=actor, request_id=issued.request_id)
        assert replay_dto.manifest_sha256 == res_cl.finalization.manifest_sha256
        assert replay_dto.signed_pdf_sha256 == res_cl.finalization.signed_pdf_sha256
        assert replay_dto.projection_status == "projected"

        # Verify operator envelope stayed V1 (`ergon_local_v1`), client envelope is V2,
        # and V1 row xmin & ciphertext are 100% unchanged!
        with _titansign_search_path(schema=schema):
            with connection.cursor() as cur:
                cur.execute(
                    f'SELECT xmin::text, key_ref, encode(ciphertext, \'hex\') '
                    f'FROM "{schema}"."signatures_signatureevidenceenvelope" '
                    f'WHERE record_id = %s',
                    [ch_op.session_id],
                )
                v1_xmin_after, v1_key_ref_after, v1_ct_after = cur.fetchone()
                cur.execute(
                    f'SELECT key_ref FROM "{schema}"."signatures_signatureevidenceenvelope" '
                    f'WHERE record_id = %s',
                    [ch_cl.session_id],
                )
                (v2_key_ref,) = cur.fetchone()
        assert v1_xmin_after == v1_xmin_before
        assert v1_key_ref_after == "ergon_local_v1"
        assert v1_ct_after == v1_ct_before
        assert v2_key_ref == "ergon_local_v2"

        # Proof 13: Verify append-only triggers still refuse UPDATE & DELETE on V1 row!
        with _titansign_search_path(schema=schema):
            env_tbl = f'"{schema}"."signatures_signatureevidenceenvelope"'
            for sql in (
                f"UPDATE {env_tbl} SET key_ref = 'tampered' WHERE record_id = %s",
                f"DELETE FROM {env_tbl} WHERE record_id = %s",
            ):
                blocked = False
                try:
                    with transaction.atomic():
                        with connection.cursor() as cur:
                            cur.execute(sql, [ch_op.session_id])
                except DatabaseError:
                    blocked = True
                assert blocked, f"Append-only trigger failed to block: {sql}"

        # Verify both V1 and V2 staged envelopes decrypt cleanly with rotated keyring provider!
        kp = build_runtime_evidence_key_provider()
        with _titansign_search_path(schema=schema):
            for sid, expected_ref in (
                (ch_op.session_id, "ergon_local_v1"),
                (ch_cl.session_id, "ergon_local_v2"),
            ):
                env = SignatureEvidenceEnvelope.objects.select_related(
                    "record__receipt__session__participant__request"
                ).get(pk=sid)
                sess = env.record.receipt.session
                req = sess.participant.request
                scope = ChallengeScope(
                    session_id=sess.pk,
                    tenant_id=str(req.tenant_id),
                    request_id=str(req.pk),
                    revision_id=str(req.revision_id),
                    participant_id=str(sess.participant_id),
                    provider=sess.provider,
                    capabilities_sha256=sess.capabilities_sha256,
                    document_sha256=req.document_sha256,
                )
                raw = read_staged_evidence(
                    expected_scope=scope,
                    expected_evidence_id=env.record.evidence_id,
                    expected_policy_sha256=req.policy_sha256,
                    expected_key_ref=expected_ref,
                    key_provider=kp,
                )
                parsed = json.loads(raw.decode("utf-8"))
                assert parsed["session_id"] == str(sid)

    # =========================================================================
    # Proof 14: Concurrency during controlled V1 -> V2 key transition
    # (4 concurrent worker threads staging & reading across the transition).
    # =========================================================================
    dossiers = [create_titan_contract_dossier(f"conc{i}", actor) for i in range(4)]
    requests_data = []
    with override_settings(
        TITANSIGN_ENABLED=True,
        TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=True,
        TITANSIGN_OPERATIONAL_FREEZE_ENABLED=True,
        TITANSIGN_EVIDENCE_WRAPPING_KEY=SEED_V1,
        TITANSIGN_EVIDENCE_KEYRING_JSON="",
        TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="",
    ):
        for draft, doc in dossiers:
            iss = comm_gw.issue_request(
                actor=actor,
                activity="titan",
                dossier_id=draft.pk,
                document_id=doc.pk,
                revision_id=None,
                event_id=None,
            )
            with _titansign_search_path(schema=schema):
                op_part = SignatureParticipant.objects.get(
                    request_id=iss.request_id, role="operator"
                )
            ch = cap_gw.issue(
                actor=actor,
                request_id=iss.request_id,
                participant_id=op_part.pk,
                document_sha256=iss.document_sha256,
                client_confirmation=None,
            )
            requests_data.append((iss, ch))

    # Threads 0 & 1 stage with V1 provider; threads 2 & 3 stage with V2 keyring concurrently.
    barrier = threading.Barrier(4)
    results = []

    def worker(idx: int):
        close_old_connections()
        iss, ch = requests_data[idx]
        from apps.signatures.consent import ConsentAcceptance
        from apps.signatures.local_keyring import VersionedLocalEvidenceKeyProvider
        from apps.signatures.native_visual_record import stage_native_visual_record
        from apps.signatures.policy_repository import load_request_policy

        kp_local = (
            VersionedLocalEvidenceKeyProvider.from_single_seed(secret_seed=SEED_V1)
            if idx < 2
            else VersionedLocalEvidenceKeyProvider.from_json(
                KEYRING_V2_JSON, expected_active_key_ref="ergon_local_v2"
            )
        )
        expected_ref = "ergon_local_v1" if idx < 2 else "ergon_local_v2"
        barrier.wait(timeout=15)
        try:
            with transaction.atomic():
                with _titansign_search_path(schema=schema):
                    from apps.signatures.models import SignatureSession

                    sess = SignatureSession.objects.select_related(
                        "participant__request"
                    ).get(pk=ch.session_id)
                    req = sess.participant.request
                    frozen_policy, _ = load_request_policy(
                        tenant_id=tenant_id, request_id=req.pk
                    )
                    scope = ChallengeScope(
                        session_id=sess.pk,
                        tenant_id=str(req.tenant_id),
                        request_id=str(req.pk),
                        revision_id=str(req.revision_id),
                        participant_id=str(sess.participant_id),
                        provider=sess.provider,
                        capabilities_sha256=sess.capabilities_sha256,
                        document_sha256=req.document_sha256,
                    )
                    ev_id = uuid4()
                    stage_native_visual_record(
                        body=visual_body(
                            str(ch.session_id), iss.document_sha256, dx=idx * 0.01
                        ),
                        expected_scope=scope,
                        expected_policy_sha256=req.policy_sha256,
                        token=ch.challenge,
                        idempotency_key=uuid4(),
                        frozen_policy=frozen_policy,
                        page_count=1,
                        acceptance=ConsentAcceptance(
                            scope=scope,
                            policy_sha256=req.policy_sha256,
                            version="v1",
                            text_sha256=op_sha,
                            locale="fr-MG",
                            actor_ref=sess.participant.signer_ref,
                            signer_ref=sess.participant.signer_ref,
                            accepted_at=timezone.now(),
                            accepted=True,
                        ),
                        consent_text_sha256=op_sha,
                        consent_locale="fr-MG",
                        evidence_id=ev_id,
                        key_provider=kp_local,
                    )
                    env = SignatureEvidenceEnvelope.objects.get(pk=ch.session_id)
                    return (
                        idx,
                        str(ch.session_id),
                        env.key_ref,
                        expected_ref,
                        str(ev_id),
                    )
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(worker, i) for i in range(4)]
        for f in futs:
            results.append(f.result())

    assert len(results) == 4
    # Verify every concurrent envelope recorded its exact key_ref and decrypts under V2!
    kp_rotated = VersionedLocalEvidenceKeyProvider.from_json(
        KEYRING_V2_JSON, expected_active_key_ref="ergon_local_v2"
    )
    with _titansign_search_path(schema=schema):
        for idx, sid_str, actual_ref, expected_ref, _ in results:
            assert actual_ref == expected_ref, (idx, actual_ref, expected_ref)
            env = SignatureEvidenceEnvelope.objects.select_related(
                "record__receipt__session__participant__request"
            ).get(pk=sid_str)
            assert env.key_ref == expected_ref
            sess = env.record.receipt.session
            req = sess.participant.request
            scope = ChallengeScope(
                session_id=sess.pk,
                tenant_id=str(req.tenant_id),
                request_id=str(req.pk),
                revision_id=str(req.revision_id),
                participant_id=str(sess.participant_id),
                provider=sess.provider,
                capabilities_sha256=sess.capabilities_sha256,
                document_sha256=req.document_sha256,
            )
            decrypted = read_staged_evidence(
                expected_scope=scope,
                expected_evidence_id=env.record.evidence_id,
                expected_policy_sha256=req.policy_sha256,
                expected_key_ref=expected_ref,
                key_provider=kp_rotated,
            )
            assert json.loads(decrypted.decode("utf-8"))["session_id"] == sid_str

    print("ALL_PG_KEYRING_PROOFS_13_14_15_VERIFIED_OK")
finally:
    with connection.cursor() as cur:
        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
"""

    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )
    assert completed.returncode == 0, (
        f"PG keyring qualification failed:\nSTDOUT:\n{completed.stdout}\n"
        f"STDERR:\n{completed.stderr}"
    )
    assert "ALL_PG_KEYRING_PROOFS_13_14_15_VERIFIED_OK" in completed.stdout
