"""ADR 0001 A1: аккаунты, серверные сессии и append-only аудит.

DDL зафиксирован в этой ревизии и не импортирует изменяемые ORM-модели.
Роли назначаются отдельно scripts/auth_db_permissions.sql; миграции запускает owner.
"""

from alembic import op

revision: str = "f2a3b4c5d6e7"
down_revision: str = "e1f2a3b4c5d6"
branch_labels: None = None
depends_on: None = None


# Default partition is a staging area; no retention job or automatic deletion in A1.
UPGRADE_SQL = (
    """
    CREATE TYPE user_role AS ENUM ('admin', 'secretary')
    """,
    """
    CREATE TABLE users (
            id UUID DEFAULT gen_random_uuid() NOT NULL,
            login TEXT NOT NULL,
            role user_role NOT NULL,
            password_hash TEXT NOT NULL,
            password_scheme TEXT DEFAULT 'argon2id' NOT NULL,
            password_changed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            temporary_password_expires_at TIMESTAMP WITH TIME ZONE,
            must_change_password BOOLEAN DEFAULT false NOT NULL,
            is_active BOOLEAN DEFAULT true NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_users_login CHECK (login ~ '^[a-z0-9._-]{3,64}$'),
            CONSTRAINT ck_users_password_scheme CHECK (password_scheme = 'argon2id'),
            CONSTRAINT ck_users_temporary_password CHECK (NOT must_change_password OR
    temporary_password_expires_at IS NOT NULL),
            CONSTRAINT ck_users_temporary_password_expiry CHECK (
                temporary_password_expires_at IS NULL OR
                temporary_password_expires_at > password_changed_at),
            UNIQUE (login)
    )
    """,
    """
    CREATE UNIQUE INDEX uq_users_login_ci ON users (lower(login))
    """,
    """
    CREATE TABLE user_sessions (
            id UUID DEFAULT gen_random_uuid() NOT NULL,
            user_id UUID NOT NULL,
            token_hash BYTEA NOT NULL,
            csrf_token_hash BYTEA NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            last_seen_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            idle_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            absolute_expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            revoked_at TIMESTAMP WITH TIME ZONE,
            revoke_reason TEXT,
            created_ip INET NOT NULL,
            user_agent TEXT NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_sessions_token_hash CHECK (octet_length(token_hash) = 32),
            CONSTRAINT ck_sessions_csrf_hash CHECK (octet_length(csrf_token_hash) = 32),
            CONSTRAINT ck_sessions_times CHECK (idle_expires_at > created_at AND
    absolute_expires_at > created_at AND idle_expires_at <= absolute_expires_at AND last_seen_at
    >= created_at),
            CONSTRAINT ck_sessions_user_agent CHECK (char_length(user_agent) <= 256),
            FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
            UNIQUE (token_hash)
    )
    """,
    """
    CREATE INDEX ix_user_sessions_absolute_expiry ON user_sessions (absolute_expires_at)
    """,
    """
    CREATE INDEX ix_user_sessions_user_revoke_expiry ON user_sessions (user_id, revoked_at,
    absolute_expires_at)
    """,
    """
    CREATE TABLE auth_pre_sessions (
            id UUID DEFAULT gen_random_uuid() NOT NULL,
            token_hash BYTEA NOT NULL,
            csrf_token_hash BYTEA NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            ip_key BYTEA NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT ck_pre_sessions_token_hash CHECK (octet_length(token_hash) = 32),
            CONSTRAINT ck_pre_sessions_csrf_hash CHECK (octet_length(csrf_token_hash) = 32),
            CONSTRAINT ck_pre_sessions_ip_key CHECK (octet_length(ip_key) = 32),
            CONSTRAINT ck_pre_sessions_expiry CHECK (expires_at > created_at),
            UNIQUE (token_hash)
    )
    """,
    """
    CREATE INDEX ix_auth_pre_sessions_expires_at ON auth_pre_sessions (expires_at)
    """,
    """
    CREATE TABLE auth_throttles (
            id UUID DEFAULT gen_random_uuid() NOT NULL,
            scope_type TEXT NOT NULL,
            scope_key_hash BYTEA NOT NULL,
            failure_count INTEGER DEFAULT '0' NOT NULL,
            window_started_at TIMESTAMP WITH TIME ZONE NOT NULL,
            locked_until TIMESTAMP WITH TIME ZONE,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            PRIMARY KEY (id),
            CONSTRAINT uq_auth_throttles_scope UNIQUE (scope_type, scope_key_hash),
            CONSTRAINT ck_auth_throttles_scope CHECK (scope_type IN ('account', 'ip')),
            CONSTRAINT ck_auth_throttles_key CHECK (octet_length(scope_key_hash) = 32),
            CONSTRAINT ck_auth_throttles_count CHECK (failure_count >= 0),
            CONSTRAINT ck_auth_throttles_expiry CHECK (expires_at > window_started_at)
    )
    """,
    """
    CREATE INDEX ix_auth_throttles_expires_at ON auth_throttles (expires_at)
    """,
    """
    CREATE TABLE audit_events (
            id UUID DEFAULT gen_random_uuid() NOT NULL,
            occurred_at TIMESTAMP WITH TIME ZONE DEFAULT clock_timestamp() NOT NULL,
            actor_user_id UUID,
            action TEXT NOT NULL,
            object_type TEXT NOT NULL,
            object_id UUID,
            outcome TEXT NOT NULL,
            ip_address INET,
            user_agent TEXT DEFAULT '' NOT NULL,
            details JSONB DEFAULT '{}' NOT NULL,
            request_id UUID,
            PRIMARY KEY (occurred_at, id),
            CONSTRAINT ck_audit_action CHECK (action IN ('login.success', 'login.failure',
    'logout', 'session.revoked', 'session.revoke_all', 'account.locked', 'account.unlocked',
    'password.changed', 'password.reset_requested', 'password.reset_completed',
    'application.created', 'application.viewed', 'application.report_downloaded',
    'application.ai_report_viewed', 'access.denied', 'account.created', 'account.disabled',
    'account.role_changed', 'account.sessions_revoked', 'ownership.assigned',
    'audit.retention_completed', 'csrf.rejected', 'session.expired', 'audit.viewed',
    'audit.exported')),
            CONSTRAINT ck_audit_outcome CHECK (outcome IN ('success', 'failure',
    'invalid_credentials', 'locked', 'disabled', 'denied', 'expired')),
            CONSTRAINT ck_audit_object_type CHECK (object_type IN ('user', 'session',
    'application', 'audit', 'route')),
            CONSTRAINT ck_audit_details CHECK (jsonb_typeof(details) = 'object' AND
    octet_length(details::text) <= 4096),
            CONSTRAINT ck_audit_user_agent CHECK (char_length(user_agent) <= 256),
            FOREIGN KEY(actor_user_id) REFERENCES users (id) ON DELETE RESTRICT
    )
     PARTITION BY RANGE (occurred_at)
    """,
    """
    CREATE INDEX ix_audit_action_time ON audit_events (action, occurred_at DESC)
    """,
    """
    CREATE INDEX ix_audit_actor_time ON audit_events (actor_user_id, occurred_at DESC)
    """,
    """
    CREATE INDEX ix_audit_object_time ON audit_events (object_type, object_id, occurred_at DESC)
    """,
    """
    CREATE INDEX ix_audit_occurred ON audit_events (occurred_at DESC)
    """,
    """
    CREATE TABLE audit_events_default PARTITION OF audit_events DEFAULT
    """,
    """
    ALTER TABLE applications ADD COLUMN created_by UUID REFERENCES users(id) ON DELETE RESTRICT
    """,
    """
    CREATE INDEX ix_applications_owner_created ON applications (created_by, created_at DESC, id
    DESC)
    """,
    """
    CREATE FUNCTION auth_deny_audit_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'audit is append-only' USING ERRCODE = '42501'; END $$
    """,
    """
    CREATE TRIGGER audit_no_update_delete BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION auth_deny_audit_mutation()
    """,
    """
    CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION auth_deny_audit_mutation()
    """,
    """
    CREATE TRIGGER audit_default_no_truncate BEFORE TRUNCATE ON audit_events_default
    FOR EACH STATEMENT EXECUTE FUNCTION auth_deny_audit_mutation()
    """,
    """
    CREATE FUNCTION auth_deny_user_delete() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'users may only be deactivated' USING ERRCODE = '42501'; END $$
    """,
    """
    CREATE TRIGGER users_no_delete BEFORE DELETE ON users
    FOR EACH ROW EXECUTE FUNCTION auth_deny_user_delete()
    """,
    """
    REVOKE ALL ON audit_events, audit_events_default FROM PUBLIC
    """,
)


def upgrade() -> None:
    for statement in UPGRADE_SQL:
        op.execute(statement)


def downgrade() -> None:
    # Export and an explicit operator decision are required before removing audit data.
    # No force flag: ordinary downgrade can only remove an unused auth schema.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM audit_events) THEN "
        "RAISE EXCEPTION 'Audit requires export and operator decision before downgrade'; "
        "END IF; END $$"
    )
    # Newer pilot tables may still be present when this auth revision is
    # downgraded directly by an operator or a legacy migration test. Remove
    # only their auth foreign keys before dropping the referenced auth tables.
    for table, constraints in {
        "pilot_attempts": (
            "pilot_attempts_session_id_fkey",
            "pilot_attempts_actor_user_id_fkey",
        ),
        "pilot_events": ("pilot_events_actor_user_id_fkey",),
        "pilot_evaluations": (
            "pilot_evaluations_actor_user_id_fkey",
            "pilot_evaluations_session_id_fkey",
        ),
        "pilot_task_feedback": ("pilot_task_feedback_actor_user_id_fkey",),
        "user_capabilities": (
            "user_capabilities_user_id_fkey",
            "user_capabilities_granted_by_fkey",
        ),
    }.items():
        for constraint in constraints:
            op.execute(f"ALTER TABLE IF EXISTS {table} DROP CONSTRAINT IF EXISTS {constraint}")
    op.drop_index("ix_applications_owner_created", table_name="applications")
    op.drop_column("applications", "created_by")
    op.drop_table("audit_events")
    op.execute("DROP FUNCTION auth_deny_audit_mutation()")
    op.drop_table("auth_throttles")
    op.drop_table("auth_pre_sessions")
    op.drop_table("user_sessions")
    op.drop_table("users")
    op.execute("DROP FUNCTION auth_deny_user_delete()")
    op.execute("DROP TYPE user_role")
