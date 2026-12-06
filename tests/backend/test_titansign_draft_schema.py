"""Isolated schema smoke test, not PostgreSQL or ERP migration validation."""

import subprocess
import sys
from pathlib import Path


def test_titansign_draft_schema():
    # Do not register the draft application or create its tables in the ERP database.
    script = """
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / 'backend'))
from django.conf import settings
settings.configure(
    INSTALLED_APPS=['apps.signatures'],
    DATABASES={'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}},
    USE_TZ=True,
)
import django
django.setup()
from django.core.checks import run_checks
from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from apps.signatures.models import SignatureParticipant, SignatureRequest, SignatureSession

assert not run_checks()
with connection.schema_editor() as editor:
    for model in (SignatureRequest, SignatureParticipant, SignatureSession):
        editor.create_model(model)


def rejected(action):
    try:
        with transaction.atomic():
            action()
    except IntegrityError:
        return
    raise AssertionError('Database accepted invalid draft signature data')


now = timezone.now()
end = now + timedelta(minutes=5)
request_data = dict(tenant_id=uuid4(), revision_id=uuid4(), document_sha256='a' * 64,
                    policy_sha256='b' * 64, created_at=now, expires_at=end)
request = SignatureRequest.objects.create(**request_data)
rejected(lambda: SignatureRequest.objects.create(**(request_data | {'state': 'bogus'})))
rejected(lambda: SignatureRequest.objects.create(**(request_data | {'expires_at': now})))
rejected(lambda: SignatureRequest.objects.create(**(request_data | {'policy_sha256': 'x'})))
participant = SignatureParticipant.objects.create(request=request, role='client',
                                                  position=1, signer_ref='person-1')
rejected(lambda: SignatureParticipant.objects.create(request=request, role='client',
                                                      position=2, signer_ref='person-2'))
rejected(lambda: SignatureParticipant.objects.create(request=request, role='operator',
                                                      position=1, signer_ref='person-2'))
rejected(lambda: SignatureParticipant.objects.create(request=request, role='operator',
                                                      position=0, signer_ref='person-2'))
other = SignatureParticipant.objects.create(request=request, role='operator',
                                            position=2, signer_ref='person-2')
session_data = dict(participant=participant, provider='web', capabilities_sha256='c' * 64,
                    challenge_digest='d' * 64, created_at=now, expires_at=end)
session = SignatureSession.objects.create(**session_data)
rejected(lambda: SignatureSession.objects.create(**(session_data | {'challenge_digest': 'e' * 64})))
rejected(lambda: SignatureSession.objects.create(**(session_data | {'participant': other})))
rejected(lambda: SignatureSession.objects.create(**(session_data | {
    'participant': other, 'challenge_digest': 'e' * 64, 'state': 'consumed'})))
rejected(lambda: SignatureSession.objects.create(**(session_data | {
    'participant': other, 'challenge_digest': 'e' * 64, 'consumed_at': now})))
rejected(lambda: SignatureSession.objects.create(**(session_data | {
    'participant': other, 'challenge_digest': 'e' * 64, 'state': 'consumed', 'consumed_at': end})))
SignatureSession.objects.filter(pk=session.pk).update(state='cancelled')
replacement = SignatureSession.objects.create(**(session_data | {'challenge_digest': 'e' * 64}))
SignatureSession.objects.filter(pk=replacement.pk).update(state='consumed', consumed_at=now)
rejected(lambda: SignatureSession.objects.create(**(session_data | {'challenge_digest': 'f' * 64})))
assert SignatureSession.objects.filter(participant=participant).count() == 2
assert not SignatureSession.objects.filter(participant=other).exists()
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
