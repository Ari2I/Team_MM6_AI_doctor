from app.config import Settings


def test_render_postgres_url_uses_psycopg_and_preserves_sslmode() -> None:
    settings = Settings(
        postgres_url="postgres://render-user:secret@db.example.test:5432/vrach?sslmode=require"
    )

    url = settings.database_url

    assert url.drivername == "postgresql+psycopg"
    assert url.host == "db.example.test"
    assert url.query["sslmode"] == "require"


def test_host_settings_remain_supported() -> None:
    settings = Settings(
        postgres_host="db",
        postgres_user="vrach",
        postgres_password="secret",
        postgres_db="vrach",
    )

    assert str(settings.database_url).startswith("postgresql+psycopg://vrach:***@db")
