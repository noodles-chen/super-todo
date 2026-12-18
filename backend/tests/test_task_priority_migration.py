from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


def test_remove_priority_preserves_data_search_and_id_history(tmp_path):
    path = Path(__file__).parents[1] / "alembic/versions/0011_remove_task_priority.py"
    spec = spec_from_file_location("remove_task_priority", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'migration.db'}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "title TEXT NOT NULL, body TEXT NOT NULL, priority INTEGER NOT NULL)"
            )
            connection.exec_driver_sql(
                "CREATE VIRTUAL TABLE task_fts USING "
                "fts5(title, body, content='tasks', content_rowid='id')"
            )
            connection.exec_driver_sql(
                "CREATE TRIGGER tasks_ai AFTER INSERT ON tasks BEGIN "
                "INSERT INTO task_fts(rowid, title, body) "
                "VALUES (new.id, new.title, new.body); END"
            )
            connection.exec_driver_sql("INSERT INTO tasks VALUES (7, 'preserved', 'body', 0)")
            connection.exec_driver_sql("INSERT INTO tasks VALUES (42, 'removed', 'body', 3)")
            connection.exec_driver_sql("DELETE FROM tasks WHERE id=42")
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
                # New databases are created from current metadata without the old column.
                migration.upgrade()
            assert "priority" not in {c["name"] for c in inspect(connection).get_columns("tasks")}
            assert connection.exec_driver_sql("SELECT * FROM tasks").all() == [
                (7, "preserved", "body")
            ]
            connection.exec_driver_sql("INSERT INTO tasks(title, body) VALUES ('created', 'new')")
            assert connection.exec_driver_sql("SELECT max(id) FROM tasks").scalar_one() == 43
            assert connection.exec_driver_sql(
                "SELECT rowid FROM task_fts WHERE task_fts MATCH 'preserved'"
            ).scalar_one() == 7
            assert connection.exec_driver_sql(
                "SELECT rowid FROM task_fts WHERE task_fts MATCH 'created'"
            ).scalar_one() == 43
    finally:
        engine.dispose()
