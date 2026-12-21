from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.services.capabilities import grant_capability, has_capability, revoke_capability


def test_unknown_capability_is_denied_without_database_lookup() -> None:
    session = Mock()
    assert not has_capability(session, uuid4(), "test_data:unknown")
    session.scalar.assert_not_called()


def test_grant_capability_is_idempotent() -> None:
    session = Mock()
    session.scalar.side_effect = [None, uuid4()]
    user_id = uuid4()
    grant_capability(session, user_id, "test_data:write", uuid4())
    grant_capability(session, user_id, "test_data:write", uuid4())
    session.add.assert_called_once()


def test_invalid_grant_and_revoke_are_rejected() -> None:
    session = Mock()
    with pytest.raises(ValueError):
        grant_capability(session, uuid4(), "test_data:unknown", uuid4())
    with pytest.raises(ValueError):
        revoke_capability(session, uuid4(), "test_data:unknown")
