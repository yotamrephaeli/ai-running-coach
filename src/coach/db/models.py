"""Database schema. Every user-owned table has a cascading, indexed `user_id`."""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column

JsonType = JSON().with_variant(JSONB(), "postgresql")

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {dict[str, Any]: JsonType, list[Any]: JsonType}  # noqa: RUF012


class IdMixin:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserOwned(IdMixin):
    """Marks a table as scoped by user; `UserScopedRepository` accepts only these."""

    @declared_attr
    def user_id(cls) -> Mapped[uuid.UUID]:
        return mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True)


class User(IdMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(100))
    ai_data_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class UserIdentity(UserOwned, Base):
    """Login methods. `password` today; `google` can be added without a users change."""

    __tablename__ = "user_identities"
    __table_args__ = (UniqueConstraint("provider", "subject"),)

    provider: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(String(320))
    password_hash: Mapped[str | None] = mapped_column(String(255))


class AuthSession(UserOwned, Base):
    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AthleteProfile(UserOwned, Base):
    __tablename__ = "athlete_profiles"
    __table_args__ = (UniqueConstraint("user_id"),)

    birth_date: Mapped[date | None] = mapped_column(Date)
    sex: Mapped[str | None] = mapped_column(String(16))
    grammatical_gender: Mapped[str | None] = mapped_column(String(16))
    weight_kg: Mapped[float | None] = mapped_column(Float)
    max_hr: Mapped[int | None] = mapped_column(Integer)
    resting_hr: Mapped[int | None] = mapped_column(Integer)
    lthr: Mapped[int | None] = mapped_column(Integer)
    experience: Mapped[str | None] = mapped_column(String(32))
    weekly_availability: Mapped[dict[str, Any]] = mapped_column(default=dict)
    injury_history: Mapped[list[Any]] = mapped_column(default=list)
    language: Mapped[str] = mapped_column(String(8), default="he")
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Jerusalem")


class Goal(UserOwned, Base):
    __tablename__ = "goals"

    race_type: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text, default="")
    race_date: Mapped[date | None] = mapped_column(Date)
    target_time_seconds: Mapped[int | None] = mapped_column(Integer)
    priority: Mapped[str] = mapped_column(String(1), default="A")
    status: Mapped[str] = mapped_column(String(16), default="active")


class GarminConnection(UserOwned, Base):
    __tablename__ = "garmin_connections"
    __table_args__ = (UniqueConstraint("user_id"),)

    provider_type: Mapped[str] = mapped_column(String(16))
    encrypted_tokens: Mapped[str | None] = mapped_column(Text)
    scopes: Mapped[list[Any]] = mapped_column(default=list)
    status: Mapped[str] = mapped_column(String(16), default="active")
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    key_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Activity(UserOwned, Base):
    __tablename__ = "activities"
    __table_args__ = (UniqueConstraint("user_id", "provider", "provider_activity_id"),)

    provider: Mapped[str] = mapped_column(String(16))
    provider_activity_id: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    sport: Mapped[str] = mapped_column(String(32))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    distance_meters: Mapped[float | None] = mapped_column(Float)
    avg_hr: Mapped[int | None] = mapped_column(Integer)
    max_hr: Mapped[int | None] = mapped_column(Integer)
    raw: Mapped[dict[str, Any]] = mapped_column(default=dict)
    fit_path: Mapped[str | None] = mapped_column(String(512))


class DailyHealth(UserOwned, Base):
    __tablename__ = "daily_health"
    __table_args__ = (UniqueConstraint("user_id", "day"),)

    day: Mapped[date] = mapped_column(Date)
    sleep_seconds: Mapped[int | None] = mapped_column(Integer)
    hrv_ms: Mapped[float | None] = mapped_column(Float)
    resting_hr: Mapped[int | None] = mapped_column(Integer)
    stress: Mapped[int | None] = mapped_column(Integer)
    body_battery: Mapped[int | None] = mapped_column(Integer)
    raw: Mapped[dict[str, Any]] = mapped_column(default=dict)


class TrainingPlan(UserOwned, Base):
    __tablename__ = "training_plans"

    goal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("goals.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16), default="active")
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    structure: Mapped[dict[str, Any]] = mapped_column(default=dict)


class PlannedWorkout(UserOwned, Base):
    __tablename__ = "planned_workouts"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_plans.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date, index=True)
    title: Mapped[str] = mapped_column(String(200))
    steps: Mapped[dict[str, Any]] = mapped_column(default=dict)
    delivery_method: Mapped[str | None] = mapped_column(String(16))
    delivery_status: Mapped[str] = mapped_column(String(16), default="pending")
    garmin_workout_id: Mapped[str | None] = mapped_column(String(64))
    remote_event_id: Mapped[str | None] = mapped_column(String(64))  # intervals.icu event


class ChatConversation(UserOwned, Base):
    __tablename__ = "chat_conversations"

    title: Mapped[str] = mapped_column(String(200), default="")


class ChatMessage(UserOwned, Base):
    __tablename__ = "chat_messages"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("chat_conversations.id", ondelete="CASCADE"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[list[Any]] = mapped_column(default=list)


class ConversationSummary(UserOwned, Base):
    __tablename__ = "conversation_summaries"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("chat_conversations.id", ondelete="CASCADE"), unique=True
    )
    summary: Mapped[str] = mapped_column(Text, default="")
    through_seq: Mapped[int] = mapped_column(Integer, default=0)


class CoachMemory(UserOwned, Base):
    __tablename__ = "coach_memory"

    fact: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32), default="general")


class WeeklyReview(UserOwned, Base):
    """Deterministic look back at a finished week; the coach explains it on request."""

    __tablename__ = "weekly_reviews"
    __table_args__ = (UniqueConstraint("user_id", "week_start"),)

    week_start: Mapped[date] = mapped_column(Date)
    metrics: Mapped[dict[str, Any]] = mapped_column(default=dict)


class LlmUsage(UserOwned, Base):
    __tablename__ = "llm_usage"

    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)


class AuditLog(UserOwned, Base):
    __tablename__ = "audit_log"

    action: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)


class GarminWebhookEvent(IdMixin, Base):
    """Idempotency record for official webhooks; resolved to a user during processing."""

    __tablename__ = "garmin_webhook_events"

    event_key: Mapped[str] = mapped_column(String(128), unique=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
