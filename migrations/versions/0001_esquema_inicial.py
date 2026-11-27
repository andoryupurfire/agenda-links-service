"""Esquema inicial: sedes, profesionales, servicios, horarios, sesiones y reservas.

Incluye btree_gist (necesario para combinar `professional_id WITH =` en un índice GiST) y el
EXCLUDE `no_overlap`: dos reservas HELD/CONFIRMED del mismo profesional no pueden solaparse.

Revision ID: 0001
Revises:
Create Date: 2026-11-26 16:50:54.805928
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.create_table(
        "services",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("cups_code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("duration_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("duration_minutes > 0", name=op.f("ck_services_duration_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_services")),
        sa.UniqueConstraint("cups_code", name=op.f("uq_services_cups_code")),
    )
    op.create_table(
        "sites",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sites")),
        sa.UniqueConstraint("name", name=op.f("uq_sites_name")),
    )
    op.create_table(
        "booking_sessions",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'ACTIVE'"), nullable=False),
        sa.Column("service_id", sa.Integer(), nullable=False),
        sa.Column("external_ref", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'USED', 'EXPIRED', 'REVOKED')",
            name=op.f("ck_booking_sessions_status"),
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name=op.f("ck_booking_sessions_expires_after_created")
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32", name=op.f("ck_booking_sessions_token_hash_sha256")
        ),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"], name=op.f("fk_booking_sessions_service_id_services")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_booking_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_booking_sessions_token_hash")),
    )
    op.create_index(
        "ix_booking_sessions_active_expires_at",
        "booking_sessions",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )
    op.create_table(
        "professionals",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("site_id", sa.Integer(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("calendar_id", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["site_id"], ["sites.id"], name=op.f("fk_professionals_site_id_sites")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_professionals")),
        sa.UniqueConstraint("calendar_id", name=op.f("uq_professionals_calendar_id")),
    )
    op.create_index(op.f("ix_professionals_site_id"), "professionals", ["site_id"], unique=False)
    op.create_table(
        "professional_services",
        sa.Column("professional_id", sa.Integer(), nullable=False),
        sa.Column("service_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["professional_id"],
            ["professionals.id"],
            name=op.f("fk_professional_services_professional_id_professionals"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
            name=op.f("fk_professional_services_service_id_services"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "professional_id", "service_id", name=op.f("pk_professional_services")
        ),
    )
    op.create_table(
        "reservations",
        sa.Column("id", sa.UUID(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("session_id", sa.UUID(), nullable=False),
        sa.Column("professional_id", sa.Integer(), nullable=False),
        sa.Column("service_id", sa.Integer(), nullable=False),
        sa.Column("period", postgresql.TSTZRANGE(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'HELD'"), nullable=False),
        sa.Column("hold_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        postgresql.ExcludeConstraint(
            (sa.column("professional_id"), "="),
            (sa.column("period"), "&&"),
            where=sa.text("status IN ('HELD', 'CONFIRMED')"),
            using="gist",
            name="no_overlap",
        ),
        sa.CheckConstraint(
            "status <> 'HELD' OR hold_expires_at IS NOT NULL",
            name=op.f("ck_reservations_held_has_expiry"),
        ),
        sa.CheckConstraint(
            "status IN ('HELD', 'CONFIRMED', 'RELEASED', 'EXPIRED', 'CANCELLED')",
            name=op.f("ck_reservations_status"),
        ),
        sa.CheckConstraint(
            "NOT isempty(period) AND NOT lower_inf(period) AND NOT upper_inf(period)"
            " AND lower_inc(period) AND NOT upper_inc(period)",
            name=op.f("ck_reservations_period_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["professional_id"],
            ["professionals.id"],
            name=op.f("fk_reservations_professional_id_professionals"),
        ),
        sa.ForeignKeyConstraint(
            ["service_id"], ["services.id"], name=op.f("fk_reservations_service_id_services")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["booking_sessions.id"],
            name=op.f("fk_reservations_session_id_booking_sessions"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reservations")),
        sa.UniqueConstraint("idempotency_key", name=op.f("uq_reservations_idempotency_key")),
    )
    op.create_index(
        "ix_reservations_held_expiry",
        "reservations",
        ["hold_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'HELD'"),
    )
    op.create_index(
        "uq_reservations_session_active",
        "reservations",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('HELD', 'CONFIRMED')"),
    )
    op.create_table(
        "work_schedules",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("professional_id", sa.Integer(), nullable=False),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.CheckConstraint("start_time < end_time", name=op.f("ck_work_schedules_time_order")),
        sa.CheckConstraint("weekday BETWEEN 1 AND 7", name=op.f("ck_work_schedules_weekday_iso")),
        sa.ForeignKeyConstraint(
            ["professional_id"],
            ["professionals.id"],
            name=op.f("fk_work_schedules_professional_id_professionals"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_work_schedules")),
        sa.UniqueConstraint(
            "professional_id",
            "weekday",
            "start_time",
            name=op.f("uq_work_schedules_professional_id_weekday_start_time"),
        ),
    )
    op.create_index(
        op.f("ix_work_schedules_professional_id"),
        "work_schedules",
        ["professional_id"],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_work_schedules_professional_id"), table_name="work_schedules")
    op.drop_table("work_schedules")
    op.drop_index(
        "uq_reservations_session_active",
        table_name="reservations",
        postgresql_where=sa.text("status IN ('HELD', 'CONFIRMED')"),
    )
    op.drop_index(
        "ix_reservations_held_expiry",
        table_name="reservations",
        postgresql_where=sa.text("status = 'HELD'"),
    )
    op.drop_table("reservations")
    op.drop_table("professional_services")
    op.drop_index(op.f("ix_professionals_site_id"), table_name="professionals")
    op.drop_table("professionals")
    op.drop_index(
        "ix_booking_sessions_active_expires_at",
        table_name="booking_sessions",
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )
    op.drop_table("booking_sessions")
    op.drop_table("sites")
    op.drop_table("services")
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
