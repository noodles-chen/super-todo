import json
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select

from app.database import Base
from app.models import AppSetting, IntegrationConfig, Task


def test_remove_grouping_cleans_schema_and_settings(tmp_path):
    path = Path(__file__).parents[1] / "alembic/versions/0012_remove_quadrants.py"
    spec = spec_from_file_location("remove_grouping", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    try:
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE quadrants (id INTEGER PRIMARY KEY)")
            connection.exec_driver_sql("ALTER TABLE tasks ADD COLUMN quadrant_id INTEGER")
            connection.exec_driver_sql("DROP INDEX ix_tasks_status_position")
            connection.exec_driver_sql(
                "CREATE INDEX ix_tasks_status_quadrant_position "
                "ON tasks(status, quadrant_id, position)"
            )
            connection.exec_driver_sql("CREATE INDEX ix_tasks_quadrant_id ON tasks(quadrant_id)")
            connection.execute(Task.__table__.insert().values(id=7, title="task", position=3))
            connection.execute(
                AppSetting.__table__.insert(),
                [{"key": "inbox_quadrant_id", "value": "1"}, {"key": "keep", "value": "yes"}],
            )
            connection.execute(
                IntegrationConfig.__table__.insert().values(
                    kind="slack", enabled=True,
                    config_json=json.dumps({"default_quadrant_id": 1, "scan_interval_minutes": 15}),
                )
            )
            before = connection.execute(select(Task)).all()
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                migration.upgrade()
            inspector = inspect(connection)
            assert "quadrants" not in inspector.get_table_names()
            assert "quadrant_id" not in {c["name"] for c in inspector.get_columns("tasks")}
            indexes = {index["name"] for index in inspector.get_indexes("tasks")}
            assert "ix_tasks_status_position" in indexes
            assert not any("quadrant" in name for name in indexes)
            assert connection.execute(select(Task)).all() == before
            assert connection.execute(select(AppSetting.key, AppSetting.value)).all() == [
                ("keep", "yes")
            ]
            config = connection.execute(select(IntegrationConfig.config_json)).scalar_one()
            assert json.loads(config) == {"scan_interval_minutes": 15}
    finally:
        engine.dispose()
