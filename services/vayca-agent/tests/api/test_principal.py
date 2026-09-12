from uuid import UUID

import pytest

from vayca_agent.api.principal import (
    PrincipalAssertionError,
    create_principal_assertion,
    verify_principal_assertion,
)

TENANT_ID = UUID("11111111-1111-1111-1111-111111111111")
USER_ID = UUID("22222222-2222-2222-2222-222222222222")


def test_principal_assertion_round_trip_and_scope_binding():
    token = create_principal_assertion(
        tenant_id=TENANT_ID, user_id=USER_ID, secret="principal-secret", now=1_000
    )
    principal = verify_principal_assertion(token, secret="principal-secret", now=1_000)
    assert principal.tenant_id == TENANT_ID
    assert principal.user_id == USER_ID


@pytest.mark.parametrize("secret", ["wrong-secret", ""])
def test_principal_assertion_rejects_tampering_or_wrong_secret(secret):
    token = create_principal_assertion(
        tenant_id=TENANT_ID, user_id=USER_ID, secret="principal-secret", now=1_000
    )
    with pytest.raises(PrincipalAssertionError):
        verify_principal_assertion(token, secret=secret, now=1_000)


def test_principal_assertion_rejects_expiry_and_payload_tampering():
    token = create_principal_assertion(
        tenant_id=TENANT_ID, user_id=USER_ID, secret="principal-secret", ttl_seconds=1, now=1_000
    )
    with pytest.raises(PrincipalAssertionError):
        verify_principal_assertion(token, secret="principal-secret", now=1_032)
    payload, signature = token.split(".")[1:]
    tampered = f"v1.{payload[:-1]}A.{signature}"
    with pytest.raises(PrincipalAssertionError):
        verify_principal_assertion(tampered, secret="principal-secret", now=1_000)
