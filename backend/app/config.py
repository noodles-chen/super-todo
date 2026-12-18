from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    agent_enabled: bool = True
    app_name: str = "Super Todo"
    api_prefix: str = "/api/v1"
    database_url: str = f"sqlite:///{PROJECT_ROOT / 'data' / 'super_todo.db'}"
    frontend_origins: str = "http://127.0.0.1:5178,http://localhost:5178"
    notification_url: str = "http://127.0.0.1:5178"
    reminder_poll_seconds: float = 10.0
    connector_poll_seconds: float = 10.0
    clickup_requirement_field_id: str = ""
    clickup_bug_field_id: str = ""
    slack_user_id: str = ""

    model_config = SettingsConfigDict(
        env_prefix="SUPER_TODO_",
        env_file=PROJECT_ROOT / ".env",
        extra="ignore",
    )

    @property
    def origins(self) -> list[str]:
        return [item.strip() for item in self.frontend_origins.split(",") if item.strip()]


settings = Settings()
