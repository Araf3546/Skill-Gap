from sqlalchemy import inspect
from sqlalchemy import text

from src.database.models import db, ensure_resume_version_column


def test_performance_indexes_exist(app):
    with app.app_context():
        indexes_by_table = {
            table: {
                tuple(index['column_names'])
                for index in inspect(db.engine).get_indexes(table)
            }
            for table in (
                'resumes',
                'resume_versions',
                'skill_feedback',
                'analyses',
            )
        }

    expected = {
        'resumes': {('user_id',)},
        'resume_versions': {('user_id',)},
        'skill_feedback': {('user_id',), ('skill_name',)},
        'analyses': {('resume_id',), ('job_description_id',)},
    }
    for table, indexes in expected.items():
        assert indexes.issubset(indexes_by_table[table])


def test_create_indexes_cli_is_safe_to_repeat(app):
    runner = app.test_cli_runner()

    first = runner.invoke(args=['create-indexes'])
    second = runner.invoke(args=['create-indexes'])

    assert first.exit_code == 0
    assert second.exit_code == 0


def test_existing_resume_table_gets_version_column(app):
    with app.app_context():
        db.drop_all()
        db.session.execute(text(
            "CREATE TABLE resume_versions (id INTEGER PRIMARY KEY)"
        ))
        db.session.execute(text("CREATE TABLE resumes (id INTEGER PRIMARY KEY)"))

        ensure_resume_version_column()

        columns = {
            column['name']
            for column in inspect(db.engine).get_columns('resumes')
        }
        assert 'resume_version_id' in columns
