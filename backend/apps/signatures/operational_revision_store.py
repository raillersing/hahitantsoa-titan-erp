"""Private append-only operational PDF snapshots (TS-019/020, candidate).

No business state writes. All callers must be authorized server services in the
same PostgreSQL transaction as issuance, holding the dossier/event/document
locks. The feature is disabled unless explicitly enabled after qualification.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from hashlib import sha256
from uuid import UUID

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_issuance import (
    ROUTES,
    FrozenOperationalDocument,
    OperationalTarget,
    issue_operational_request,
    validate_target,
)
from apps.signatures.pdf_limits import (
    PDF_READ_CHUNK_BYTES,
    has_basic_pdf_envelope,
    resolve_pdf_limit,
)

_ERROR = "signature_operational_revision_invalid"
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,62}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_COLUMNS = (
    "revision_id, tenant_id, activity, dossier_id, document_id, event_id, "
    "template_key, application_id, pdf_sha256, pdf_size"
)


@dataclass(frozen=True, slots=True)
class OperationalRevision:
    target: OperationalTarget
    template_key: str
    application_id: UUID | None
    pdf_sha256: str
    pdf_bytes: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class OperationalSigningInputs:
    policy_key: str
    participants: tuple
    available_methods: frozenset[str]


def _fail():
    raise SignatureLifecycleError(_ERROR)


def _table(schema):
    if (
        not isinstance(schema, str)
        or not _SCHEMA.fullmatch(schema)
        or schema in {"public", "information_schema"}
        or schema.startswith("pg_")
    ):
        _fail()
    return f'"{schema}"."titansign_operational_revision"'


def revision_schema_statements(schema: str) -> tuple[str, ...]:
    """Candidate migration DDL. Restricted app role needs SELECT/INSERT only."""
    table = _table(schema)
    zero = "00000000-0000-0000-0000-000000000000"
    return (
        f"""CREATE TABLE {table} (
            revision_id uuid PRIMARY KEY CHECK (revision_id <> '{zero}'::uuid),
            tenant_id uuid NOT NULL CHECK (tenant_id <> '{zero}'::uuid),
            activity varchar(16) NOT NULL CHECK (activity IN ('titan', 'hahitantsoa')),
            dossier_id uuid NOT NULL CHECK (dossier_id <> '{zero}'::uuid),
            document_id uuid NOT NULL CHECK (document_id <> '{zero}'::uuid),
            event_id uuid CHECK (event_id <> '{zero}'::uuid),
            template_key varchar(128) NOT NULL,
            application_id uuid CHECK (application_id <> '{zero}'::uuid),
            pdf_sha256 varchar(64) NOT NULL CHECK (pdf_sha256 ~ '^[0-9a-f]{{64}}$'),
            pdf_size bigint NOT NULL CHECK (pdf_size > 0),
            pdf_bytes bytea NOT NULL,
            created_at timestamptz NOT NULL DEFAULT pg_catalog.clock_timestamp(),
            UNIQUE (tenant_id, document_id, pdf_sha256),
            CHECK (pdf_size = pg_catalog.octet_length(pdf_bytes)),
            CHECK (pdf_sha256 = pg_catalog.encode(pg_catalog.sha256(pdf_bytes), 'hex'))
        )""",
        "CREATE TRIGGER ts_operational_revision_append_only "
        "BEFORE UPDATE OR DELETE OR TRUNCATE "
        f"ON {table} FOR EACH STATEMENT "
        f'EXECUTE FUNCTION "{schema}"."ts_reject_evidence_mutation"()',
        f"ALTER TABLE {table} ENABLE ALWAYS TRIGGER ts_operational_revision_append_only",
    )


def _db(using, tenant_id):
    from django.conf import settings
    from django.db import connections

    if using != "default":
        _fail()
    db = connections[using]
    configured = getattr(settings, "TITANSIGN_SINGLE_TENANT_ID", None)
    try:
        configured = UUID(configured) if isinstance(configured, str) else configured
    except ValueError:
        _fail()
    schema = getattr(settings, "TITANSIGN_SCHEMA", None)
    if (
        configured != tenant_id
        or db.vendor != "postgresql"
        or not db.in_atomic_block
        or getattr(settings, "TITANSIGN_OPERATIONAL_FREEZE_ENABLED", False) is not True
    ):
        _fail()
    return db, _table(schema)


def _metadata(target, template_key, application_id, digest):
    validate_target(target)
    route = ROUTES.get(template_key) if isinstance(template_key, str) else None
    if (
        route is None
        or route.activity not in (target.activity, "shared")
        or (route.operation is None) != (target.event_id is None)
        or (
            application_id is not None
            and (not isinstance(application_id, UUID) or not application_id.int)
        )
        or (route.current_contract and application_id is None)
        or not isinstance(digest, str)
        or not _DIGEST.fullmatch(digest)
    ):
        _fail()
    return (
        target.revision_id,
        target.tenant_id,
        target.activity,
        target.dossier_id,
        target.document_id,
        target.event_id,
        template_key,
        application_id,
        digest,
    )


def _validate_bytes(data, digest, limit):
    if (
        type(data) is not bytes
        or not 0 < len(data) <= limit
        or sha256(data).hexdigest() != digest
        or not has_basic_pdf_envelope(data)
    ):
        _fail()


def _select_metadata(cursor, table, target):
    cursor.execute(
        f"SELECT {_COLUMNS} FROM {table} WHERE tenant_id = %s AND revision_id = %s",
        [target.tenant_id, target.revision_id],
    )
    return cursor.fetchone()


def resolve_revision_target(*, target, template_key, application_id, digest, using="default"):
    """Reuse a durable revision for the exact document bytes and provenance.

    Called only after the real issuance service locks and authorizes the document.
    A duplicate fingerprint with conflicting event/application is not a new revision.
    """
    expected = _metadata(target, template_key, application_id, digest)
    db, table = _db(using, target.tenant_id)
    with db.cursor() as cursor:
        cursor.execute(
            f"SELECT {_COLUMNS} FROM {table} WHERE tenant_id = %s "
            "AND document_id = %s AND pdf_sha256 = %s",
            [target.tenant_id, target.document_id, digest],
        )
        row = cursor.fetchone()
    if row is None:
        return target
    if not isinstance(row[0], UUID) or not row[0].int or tuple(row[1:9]) != expected[1:]:
        _fail()
    return replace(target, revision_id=row[0])


def load_operational_revision(
    *, target, template_key, application_id, digest, tenant_max_pdf_bytes=None, using="default"
):
    """Read only an exact authorized binding; check size before loading bytea."""
    expected = _metadata(target, template_key, application_id, digest)
    limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    db, table = _db(using, target.tenant_id)
    with db.cursor() as cursor:
        row = _select_metadata(cursor, table, target)
        if row is None:
            return None
        if tuple(row[:9]) != expected or type(row[9]) is not int or not 0 < row[9] <= limit:
            _fail()
        cursor.execute(
            f"SELECT pdf_bytes FROM {table} WHERE tenant_id = %s AND revision_id = %s "
            "AND pdf_size = %s AND pg_catalog.octet_length(pdf_bytes) = %s",
            [target.tenant_id, target.revision_id, row[9], row[9]],
        )
        payload = cursor.fetchone()
    if payload is None or not isinstance(payload[0], (bytes, memoryview)):
        _fail()
    content = bytes(payload[0])
    if len(content) != row[9]:
        _fail()
    _validate_bytes(content, digest, limit)
    return OperationalRevision(target, template_key, application_id, digest, content)


def store_operational_revision(revision, *, tenant_max_pdf_bytes=None, using="default"):
    """Insert exact immutable bytes or verify idempotent replay; never overwrite."""
    if not isinstance(revision, OperationalRevision):
        _fail()
    target = revision.target
    expected = _metadata(
        target, revision.template_key, revision.application_id, revision.pdf_sha256
    )
    limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    _validate_bytes(revision.pdf_bytes, revision.pdf_sha256, limit)
    db, table = _db(using, target.tenant_id)
    with db.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} ({_COLUMNS}, pdf_bytes) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT DO NOTHING",
            [*expected, len(revision.pdf_bytes), revision.pdf_bytes],
        )
    persisted = load_operational_revision(
        target=target,
        template_key=revision.template_key,
        application_id=revision.application_id,
        digest=revision.pdf_sha256,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        using=using,
    )
    if persisted != revision:
        _fail()
    return persisted


def read_source_pdf(*, document, open_private, tenant_max_pdf_bytes=None):
    """Read the current ERP artifact via a canonical document-owned key only."""
    digest = document.pdf_content_checksum
    document_id = document.pk
    if (
        not isinstance(document_id, UUID)
        or not document_id.int
        or not isinstance(digest, str)
        or not _DIGEST.fullmatch(digest)
        or not callable(open_private)
    ):
        _fail()
    keys = {f"documents/{document_id}/{digest[:12]}.pdf", f"documents/{document_id}/{digest}.pdf"}
    if not isinstance(document.pdf_storage_path, str) or document.pdf_storage_path not in keys:
        _fail()
    limit = resolve_pdf_limit(tenant_max_pdf_bytes=tenant_max_pdf_bytes)
    data = bytearray()
    hasher = sha256()
    try:
        with open_private(document.pdf_storage_path) as stream:
            while True:
                size = min(PDF_READ_CHUNK_BYTES, limit - len(data) + 1)
                chunk = stream.read(size)
                if type(chunk) is not bytes or len(chunk) > size:
                    _fail()
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > limit:
                    _fail()
                hasher.update(chunk)
    except Exception:
        raise SignatureLifecycleError(_ERROR) from None
    content = bytes(data)
    if not content or hasher.hexdigest() != digest or not has_basic_pdf_envelope(content):
        _fail()
    return content


def issue_persisted_operational_request(
    *,
    actor,
    target,
    policies,
    approved_template_policies,
    resolve_signing_inputs,
    read_page_count,
    tenant_max_pdf_bytes=None,
    using="default",
):
    """Use the real issuance adapter with the durable resolver, not caller PDF bytes.

    `target.revision_id` is a server-allocated candidate UUID, never a client
    identity. The durable resolver reuses an existing UUID under the dossier
    lock. `resolve_signing_inputs` is a server policy/identity resolver, not a
    request payload. Existing snapshots are reused only for the exact same
    binding. No network or storage writes.
    """
    from django.conf import settings
    from django.core.files.storage import default_storage

    if getattr(settings, "TITANSIGN_OPERATIONAL_FREEZE_ENABLED", False) is not True or not callable(
        resolve_signing_inputs
    ):
        _fail()

    def resolve_id(locked_target, document, application_id, alias):
        if locked_target != target or alias != using:
            _fail()
        return resolve_revision_target(
            target=locked_target,
            template_key=document.template_key,
            application_id=application_id,
            digest=document.pdf_content_checksum,
            using=alias,
        )

    def resolve(locked_target, document, application_id, alias):
        if replace(locked_target, revision_id=target.revision_id) != target or alias != using:
            _fail()
        revision = load_operational_revision(
            target=locked_target,
            template_key=document.template_key,
            application_id=application_id,
            digest=document.pdf_content_checksum,
            tenant_max_pdf_bytes=tenant_max_pdf_bytes,
            using=alias,
        )
        if revision is None:
            content = read_source_pdf(
                document=document,
                open_private=lambda key: default_storage.open(key, "rb"),
                tenant_max_pdf_bytes=tenant_max_pdf_bytes,
            )
            revision = store_operational_revision(
                OperationalRevision(
                    locked_target,
                    document.template_key,
                    application_id,
                    document.pdf_content_checksum,
                    content,
                ),
                tenant_max_pdf_bytes=tenant_max_pdf_bytes,
                using=alias,
            )
        inputs = resolve_signing_inputs(locked_target, document, alias)
        if not isinstance(inputs, OperationalSigningInputs):
            _fail()
        return FrozenOperationalDocument(
            locked_target,
            revision.template_key,
            revision.application_id,
            revision.pdf_sha256,
            revision.pdf_bytes,
            inputs.policy_key,
            inputs.participants,
            inputs.available_methods,
        )

    return issue_operational_request(
        actor=actor,
        target=target,
        policies=policies,
        approved_template_policies=approved_template_policies,
        resolve_frozen_document=resolve,
        read_page_count=read_page_count,
        resolve_revision_target=resolve_id,
        tenant_max_pdf_bytes=tenant_max_pdf_bytes,
        using=using,
    )
