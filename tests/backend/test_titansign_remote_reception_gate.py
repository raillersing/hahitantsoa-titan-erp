from types import SimpleNamespace

import pytest

from apps.signatures.remote.reception_gate import (
    isolated_reception_configured,
    post_otp_contract_present,
    validated_https_origin,
)


@pytest.mark.parametrize(
    "value", ["https://example.invalid", "https://localhost:8443/", "https://[::1]:8443"]
)
def test_valid_origins(value):
    assert validated_https_origin(value) == value.rstrip("/")


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "http://localhost",
        "https://",
        "https://a.invalid/path",
        "https://a.invalid?",
        "https://a.invalid#",
        "https://user@a.invalid",
        "https://user:pass@a.invalid",
        "https://a.invalid:0",
        "https://a.invalid:99999",
        "https://a.invalid\\path",
        " https://a.invalid",
        "https://a.invalid\n",
        "https://%61.invalid",
    ],
)
def test_invalid_origins(value):
    with pytest.raises(ValueError):
        validated_https_origin(value)


def configured():
    return SimpleNamespace(
        TITANSIGN_PRIVATE_COLLECTIVE_UAT=True,
        TITANSIGN_ENABLED=True,
        TITANSIGN_REMOTE_SIGNING_ENABLED=True,
        TITANSIGN_REMOTE_ISOLATED_RECEPTION=True,
        TITANSIGN_REMOTE_SIMULATED_OTP_ECHO=True,
        TITANSIGN_REMOTE_RECEPTION_QUALIFIED=True,
        TITANSIGN_REMOTE_PUBLIC_ORIGIN="https://remote.example.invalid",
        TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY="0123456789abcdefghijklmnopqrstuvwxyzABCDE",
    )


def test_all_gates_required():
    assert isolated_reception_configured(configured())
    assert not isolated_reception_configured(SimpleNamespace())


@pytest.mark.parametrize(
    "key",
    [
        "TITANSIGN_PRIVATE_COLLECTIVE_UAT",
        "TITANSIGN_ENABLED",
        "TITANSIGN_REMOTE_SIGNING_ENABLED",
        "TITANSIGN_REMOTE_ISOLATED_RECEPTION",
        "TITANSIGN_REMOTE_SIMULATED_OTP_ECHO",
        "TITANSIGN_REMOTE_RECEPTION_QUALIFIED",
    ],
)
@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_no_truthy_flag_bypass(key, value):
    s = configured()
    setattr(s, key, value)
    assert not isolated_reception_configured(s)


@pytest.mark.parametrize("key", ["", "weak", "a" * 32, "abc" * 11, "a" * 65, None])
def test_reject_bad_key(key):
    s = configured()
    s.TITANSIGN_REMOTE_ATTEMPT_HMAC_KEY = key
    assert not isolated_reception_configured(s)


def test_requires_https():
    s = configured()
    s.TITANSIGN_REMOTE_PUBLIC_ORIGIN = "http://localhost"
    assert not isolated_reception_configured(s)


def test_required_credential_interface():
    def protected(*, remote_session):
        return remote_session

    def optional(*, remote_session=None):
        return remote_session

    def legacy(*, token):
        return token

    s = SimpleNamespace(
        preview_remote_original_pdf=protected,
        redeem_and_sign_remote=protected,
        download_remote_final_pdf=protected,
    )
    assert post_otp_contract_present(s)
    for invalid in (optional, legacy, None):
        s.download_remote_final_pdf = invalid
        assert not post_otp_contract_present(s)
    assert not post_otp_contract_present(SimpleNamespace())
