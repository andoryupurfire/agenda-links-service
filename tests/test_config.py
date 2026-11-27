import pytest
from pydantic import ValidationError

from app.config import Settings

BASE = {
    "FRONTEND_BASE_URL": "http://localhost:5173",
    "INTERNAL_API_KEY": "k",
    "DATABASE_URL": "postgresql+asyncpg://x@localhost/x",
}


@pytest.mark.parametrize("ttl", [15, 30])
def test_link_ttl_valido(ttl: int) -> None:
    assert Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=ttl).LINK_TTL_MINUTES == ttl


@pytest.mark.parametrize("ttl", [0, 2, 20, 60])
def test_link_ttl_invalido_en_produccion(ttl: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=ttl)


@pytest.mark.parametrize("ttl", ["15", "30"])
def test_link_ttl_desde_env_como_texto(ttl: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LINK_TTL_MINUTES", ttl)
    assert Settings(_env_file=None, **BASE).LINK_TTL_MINUTES == int(ttl)


def test_por_defecto_es_produccion_con_15_y_30() -> None:
    s = Settings(_env_file=None, **BASE)
    assert s.APP_ENV == "production"
    assert s.ALLOWED_TTL_MINUTES == [15, 30]


def test_demo_permite_2_15_y_30() -> None:
    s = Settings(_env_file=None, **BASE, APP_ENV="demo")
    assert s.ALLOWED_TTL_MINUTES == [2, 15, 30]


def test_demo_acepta_link_ttl_de_2() -> None:
    s = Settings(_env_file=None, **BASE, APP_ENV="demo", LINK_TTL_MINUTES=2)
    assert s.LINK_TTL_MINUTES == 2


def test_allowed_ttl_desde_env_como_lista(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "demo")
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "30, 5,15")
    assert Settings(_env_file=None, **BASE).ALLOWED_TTL_MINUTES == [5, 15, 30]


def test_produccion_puede_restringir_a_solo_15(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "15")
    assert Settings(_env_file=None, **BASE).ALLOWED_TTL_MINUTES == [15]


@pytest.mark.parametrize("allowed", ["2,15,30", "15,30,45", "60"])
def test_produccion_rechaza_ttl_fuera_de_rn11(
    allowed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", allowed)
    with pytest.raises(ValidationError, match="RN-11"):
        Settings(_env_file=None, **BASE)


@pytest.mark.parametrize("allowed", ["", "0,15", "-2"])
def test_allowed_ttl_invalido(allowed: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "demo")
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", allowed)
    if allowed == "":  # vacío = usar el valor por defecto del entorno
        assert Settings(_env_file=None, **BASE).ALLOWED_TTL_MINUTES == [2, 15, 30]
        return
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE)


def test_link_ttl_debe_estar_entre_los_permitidos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLOWED_TTL_MINUTES", "15")
    with pytest.raises(ValidationError, match="LINK_TTL_MINUTES"):
        Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=30)


def test_app_env_desconocido(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE, APP_ENV="staging")


def test_cors_origins_desde_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "https://a.netlify.app, http://localhost:5173")
    s = Settings(_env_file=None, **BASE)
    assert s.CORS_ORIGINS == ["https://a.netlify.app", "http://localhost:5173"]


def test_api_key_no_se_imprime() -> None:
    s = Settings(_env_file=None, **{**BASE, "INTERNAL_API_KEY": "clave-super-secreta"})
    assert "clave-super-secreta" not in repr(s)
    assert s.INTERNAL_API_KEY.get_secret_value() == "clave-super-secreta"
