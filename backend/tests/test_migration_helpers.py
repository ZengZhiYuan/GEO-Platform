"""Regression tests for PostgreSQL migration helper URLs."""

from sqlalchemy.engine import make_url

from tests.migration_helpers import postgres_admin_url


def test_postgres_admin_url_preserves_password_when_switching_database():
    database_url = (
        "postgresql+psycopg2://migration_user:p%40ssword@localhost:5432/"
        "geo_migration_test"
    )

    admin_url = make_url(postgres_admin_url(database_url))

    assert admin_url.database == "postgres"
    assert admin_url.password == "p@ssword"
