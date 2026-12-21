"""Добавить безсодержательные audit-действия для пилотных данных."""

from alembic import op

revision: str = "i9j0k1l2m3n4"
down_revision: str = "h8i9j0k1l2m3"
branch_labels: None = None
depends_on: None = None

_ACTIONS = (
    "'login.success', 'login.failure', 'logout', 'session.revoked', 'session.revoke_all', "
    "'account.locked', 'account.unlocked', 'password.changed', 'password.reset_requested', "
    "'password.reset_completed', 'application.created', 'application.viewed', "
    "'application.report_downloaded', 'application.ai_report_viewed', 'access.denied', "
    "'account.created', 'account.disabled', 'account.role_changed', 'account.sessions_revoked', "
    "'ownership.assigned', 'audit.retention_completed', 'csrf.rejected', 'session.expired', "
    "'audit.viewed', 'audit.exported'"
)


def _set_constraint(actions: str) -> None:
    op.execute("ALTER TABLE audit_events DROP CONSTRAINT ck_audit_action")
    op.execute(
        "ALTER TABLE audit_events ADD CONSTRAINT ck_audit_action CHECK (action IN ("
        + actions
        + "))"
    )


def upgrade() -> None:
    _set_constraint(
        _ACTIONS + ", 'test_data.exported', 'test_data.purged', 'test_data.mode_changed'"
    )


def downgrade() -> None:
    _set_constraint(_ACTIONS)
