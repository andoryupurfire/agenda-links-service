import pytest
from pydantic import ValidationError
from sqlalchemy import make_url

from app.config import Settings, normalize_database_url

BASE = {
    "FRONTEND_BASE_URL": "http://localhost:5173",
    "INTERNAL_API_KEY": "k",
    "DATABASE_URL": "postgresql+asyncpg://x@localhost/x",
}


# ---------- ENV y vigencias ----------


@pytest.mark.parametrize("ttl", [15, 30])
def test_link_ttl_valido(ttl: int) -> None:
    assert Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=ttl).LINK_TTL_MINUTES == ttl


@pytest.mark.parametrize("ttl", [0, 2, 20, 60])
def test_link_ttl_invalido_en_prod(ttl: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=ttl)


@pytest.mark.parametrize("ttl", ["15", "30"])
def test_link_ttl_desde_env_como_texto(ttl: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LINK_TTL_MINUTES", ttl)
    assert Settings(_env_file=None, **BASE).LINK_TTL_MINUTES == int(ttl)


def test_por_defecto_es_prod_con_15_y_30() -> None:
    s = Settings(_env_file=None, **BASE)
    assert s.ENV == "prod"
    assert s.ALLOWED_TTL_MINUTES == [15, 30]
    assert s.docs_enabled is False


def test_demo_permite_2_15_y_30_y_muestra_docs() -> None:
    s = Settings(_env_file=None, **BASE, ENV="demo")
    assert s.ALLOWED_TTL_MINUTES == [2, 15, 30]
    assert s.docs_enabled is True


def test_env_desde_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "demo")
    assert Settings(_env_file=None, **BASE).ENV == "demo"


def test_demo_acepta_link_ttl_de_2() -> None:
    s = Settings(_env_file=None, **BASE, ENV="demo", LINK_TTL_MINUTES=2)
    assert s.LINK_TTL_MINUTES == 2


def test_allowed_ttl_desde_env_como_lista(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "demo")
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "30, 5,15")
    assert Settings(_env_file=None, **BASE).ALLOWED_TTL_MINUTES == [5, 15, 30]


def test_prod_puede_restringir_a_solo_15(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "15")
    assert Settings(_env_file=None, **BASE).ALLOWED_TTL_MINUTES == [15]


@pytest.mark.parametrize("allowed", ["2,15,30", "15,30,45", "60"])
def test_prod_rechaza_ttl_fuera_de_rn11(allowed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", allowed)
    with pytest.raises(ValidationError, match="RN-11"):
        Settings(_env_file=None, **BASE)


@pytest.mark.parametrize("allowed", ["0,15", "-2"])
def test_allowed_ttl_invalido(allowed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "demo")
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", allowed)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE)


def test_allowed_ttl_vacio_usa_el_defecto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "demo")
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "")
    assert Settings(_env_file=None, **BASE).ALLOWED_TTL_MINUTES == [2, 15, 30]


def test_link_ttl_debe_estar_entre_los_permitidos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "15")
    with pytest.raises(ValidationError, match="LINK_TTL_MINUTES"):
        Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=30)


@pytest.mark.parametrize("env", ["production", "staging", "dev"])
def test_env_desconocido(env: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE, ENV=env)


# ---------- SEED_DEMO y pool ----------


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("false", False), ("1", True)])
def test_seed_demo(raw: str, expected: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEED_DEMO", raw)
    assert Settings(_env_file=None, **BASE).SEED_DEMO is expected


def test_seed_demo_apagado_por_defecto() -> None:
    assert Settings(_env_file=None, **BASE).SEED_DEMO is False


def test_pool_pequeno_por_defecto() -> None:
    s = Settings(_env_file=None, **BASE)
    assert (s.DB_POOL_SIZE, s.DB_MAX_OVERFLOW) == (3, 2)


def test_pool_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_POOL_SIZE", "2")
    monkeypatch.setenv("DB_MAX_OVERFLOW", "0")
    s = Settings(_env_file=None, **BASE)
    assert (s.DB_POOL_SIZE, s.DB_MAX_OVERFLOW) == (2, 0)


def test_pool_no_puede_ser_cero() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE, DB_POOL_SIZE=0)


# ---------- DATABASE_URL ----------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Render entrega postgresql:// (y Heroku-style postgres://): se pasa a asyncpg.
        (
            "postgresql://u:p@dpg-abc123-a/agenda",
            "postgresql+asyncpg://u:p@dpg-abc123-a/agenda",
        ),
        (
            "postgres://u:p@dpg-abc123-a:5432/agenda",
            "postgresql+asyncpg://u:p@dpg-abc123-a:5432/agenda",
        ),
        ("postgresql+psycopg://u:p@localhost/agenda", "postgresql+asyncpg://u:p@localhost/agenda"),
        # Ya correcta: no se toca.
        (
            "postgresql+asyncpg://u:p@localhost:5432/agenda",
            "postgresql+asyncpg://u:p@localhost:5432/agenda",
        ),
    ],
)
def test_convierte_a_asyncpg(raw: str, expected: str) -> None:
    assert normalize_database_url(raw) == expected


@pytest.mark.parametrize("mode", ["require", "verify-full", "prefer", "disable"])
def test_sslmode_se_traduce_a_ssl_de_asyncpg(mode: str) -> None:
    # asyncpg no entiende `sslmode` (libpq); su parámetro equivalente es `ssl`.
    url = make_url(normalize_database_url(f"postgresql://u:p@host.example.com/db?sslmode={mode}"))
    assert dict(url.query) == {"ssl": mode}


def test_host_externo_de_render_exige_ssl() -> None:
    url = make_url(
        normalize_database_url("postgresql://u:p@dpg-abc123-a.virginia-postgres.render.com/agenda")
    )
    assert url.query["ssl"] == "require"


@pytest.mark.parametrize("host", ["dpg-abc123-a", "localhost", "127.0.0.1", "db"])
def test_host_interno_o_local_no_fuerza_ssl(host: str) -> None:
    url = make_url(normalize_database_url(f"postgresql://u:p@{host}/agenda"))
    assert "ssl" not in url.query


def test_ssl_explicito_gana() -> None:
    url = make_url(
        normalize_database_url("postgresql://u:p@x.oregon-postgres.render.com/db?ssl=verify-full")
    )
    assert dict(url.query) == {"ssl": "verify-full"}


def test_password_con_caracteres_especiales_se_conserva() -> None:
    url = make_url(normalize_database_url("postgresql://u:p%40ss%3Aw%2Frd@dpg-x-a/db"))
    assert url.password == "p@ss:w/rd"


def test_otros_parametros_se_conservan() -> None:
    url = make_url(normalize_database_url("postgresql://u:p@h/db?application_name=agenda"))
    assert url.query["application_name"] == "agenda"


@pytest.mark.parametrize("raw", ["mysql://u:p@h/db", "sqlite:///x.db"])
def test_rechaza_bases_que_no_son_postgres(raw: str) -> None:
    with pytest.raises(ValueError, match="PostgreSQL"):
        normalize_database_url(raw)


def test_settings_normaliza_database_url() -> None:
    s = Settings(_env_file=None, **{**BASE, "DATABASE_URL": "postgresql://u:p@dpg-x-a/agenda"})
    assert s.DATABASE_URL == "postgresql+asyncpg://u:p@dpg-x-a/agenda"


# ---------- otros ----------


def test_cors_origins_desde_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "https://a.netlify.app, http://localhost:5173")
    s = Settings(_env_file=None, **BASE)
    assert s.CORS_ORIGINS == ["https://a.netlify.app", "http://localhost:5173"]


def test_api_key_no_se_imprime() -> None:
    s = Settings(_env_file=None, **{**BASE, "INTERNAL_API_KEY": "clave-super-secreta"})
    assert "clave-super-secreta" not in repr(s)
    assert s.INTERNAL_API_KEY.get_secret_value() == "clave-super-secreta"
