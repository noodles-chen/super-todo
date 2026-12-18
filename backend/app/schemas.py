from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

TaskStatus = Literal["todo", "in_progress", "completed"]


def to_utc_naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


class TimestampResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_serializer("*", when_used="json", check_fields=False)
    def serialize_values(self, value: Any) -> Any:
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")
        return value


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    body: str = ""
    status: TaskStatus = "todo"
    start_at: datetime | None = None
    due_at: datetime | None = None
    all_day: bool = False
    reminder_at: datetime | None = None
    review_required: bool = False
    external_url: str | None = None

    @field_validator("start_at", "due_at", "reminder_at", mode="after")
    @classmethod
    def normalize_dates(cls, value: datetime | None) -> datetime | None:
        return to_utc_naive(value)

    @model_validator(mode="after")
    def validate_schedule(self) -> "TaskCreate":
        if self.start_at and self.due_at and self.start_at >= self.due_at:
            raise ValueError("开始时间必须早于截止时间")
        return self


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    body: str | None = None
    status: TaskStatus | None = None
    position: float | None = None
    start_at: datetime | None = None
    due_at: datetime | None = None
    all_day: bool | None = None
    reminder_at: datetime | None = None
    review_required: bool | None = None
    external_url: str | None = None

    @field_validator("start_at", "due_at", "reminder_at", mode="after")
    @classmethod
    def normalize_dates(cls, value: datetime | None) -> datetime | None:
        return to_utc_naive(value)


class TaskRead(TimestampResponse):
    id: int
    title: str
    body: str
    status: TaskStatus
    position: float
    start_at: datetime | None
    due_at: datetime | None
    all_day: bool
    reminder_at: datetime | None
    reminder_fired_at: datetime | None
    notification_error: str | None
    completed_at: datetime | None
    review_required: bool
    source_type: str | None
    external_url: str | None
    clickup_task_id: str | None
    created_at: datetime
    updated_at: datetime


class TaskList(BaseModel):
    items: list[TaskRead]
    total: int


class SnoozeRequest(BaseModel):
    minutes: int | None = Field(default=None, gt=0, le=1440)
    until: datetime | None = None

    @field_validator("until", mode="after")
    @classmethod
    def normalize_until(cls, value: datetime | None) -> datetime | None:
        return to_utc_naive(value)

    @model_validator(mode="after")
    def validate_choice(self) -> "SnoozeRequest":
        if (self.minutes is None) == (self.until is None):
            raise ValueError("必须且只能提供 minutes 或 until")
        return self


class IngestTask(BaseModel):
    source: str = Field(min_length=1, max_length=80)
    external_id: str = Field(min_length=1, max_length=300)
    title: str = Field(min_length=1, max_length=300)
    body: str = ""
    start_at: datetime | None = None
    due_at: datetime | None = None
    all_day: bool = False
    reminder_at: datetime | None = None
    review_required: bool = False
    external_url: str | None = None
    clickup_task_id: str | None = Field(default=None, min_length=1, max_length=120)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("start_at", "due_at", "reminder_at", mode="after")
    @classmethod
    def normalize_dates(cls, value: datetime | None) -> datetime | None:
        return to_utc_naive(value)

    @model_validator(mode="after")
    def validate_schedule(self) -> "IngestTask":
        if self.start_at and self.due_at and self.start_at >= self.due_at:
            raise ValueError("开始时间必须早于截止时间")
        return self


class IngestResponse(BaseModel):
    created: bool
    task: TaskRead


class IntegrationUpsert(BaseModel):
    enabled: bool = False
    config: dict[str, Any] = Field(default_factory=dict)


class IntegrationRead(TimestampResponse):
    kind: str
    enabled: bool
    config: dict[str, Any]
    last_sync_at: datetime | None
    last_error: str | None
    updated_at: datetime


class RestorePayload(BaseModel):
    schema_version: Literal[4]
    exported_at: str | None = None
    tasks: list[dict[str, Any]]
    task_sources: list[dict[str, Any]]
    task_sessions: list[dict[str, Any]] = Field(default_factory=list)
    session_events: list[dict[str, Any]] = Field(default_factory=list)
    settings: dict[str, str] = Field(default_factory=dict)
