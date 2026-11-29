from datetime import UTC, datetime

from melonclaw.repository.accounts import _public_account_user


def test_bound_phone_is_separate_from_registration_evidence():
    stamp = datetime(2026, 11, 29, tzinfo=UTC)
    row = dict(user_id="alice", user_name_zh="Alice", tenant_id="default", tenant_role="member",
               tenant_status="active", created_at=stamp, tenant_name_zh="默认", tenant_enabled=True,
               verification_id=None, method=None, phone_tail=None, verified_at=None,
               bound_phone_tail="8000", bound_at=stamp, bound_verification_id="b" * 32,
               deleted_phone_tail=None, deleted_phone_bound_at=None, deleted_phone_verification_id=None)
    result = _public_account_user(row)
    assert result["phone_verified"] is False
    assert result["phone_bound"] is True
    assert result["bound_phone_tail"] == "8000"
    assert result["phone_bound_at"] == stamp
    assert result["bound_verification_id"] == "b" * 32
    assert result["verification_id"] is None
    row.update(bound_phone_tail=None, bound_at=None, bound_verification_id=None,
               deleted_phone_tail="8000", deleted_phone_bound_at=stamp, deleted_phone_verification_id="b" * 32)
    deleted = _public_account_user(row)
    assert deleted["phone_bound"] is False
    assert deleted["deleted_phone_verification_id"] == "b" * 32
