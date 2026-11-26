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


@pytest.mark.parametrize("ttl", [0, 20, 60])
def test_link_ttl_invalido(ttl: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **BASE, LINK_TTL_MINUTES=ttl)


@pytest.mark.parametrize("ttl", ["15", "30"])
def test_link_ttl_desde_env_como_texto(ttl: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LINK_TTL_MINUTES", ttl)
    assert Settings(_env_file=None, **BASE).LINK_TTL_MINUTES == int(ttl)


def test_cors_origins_desde_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "https://a.netlify.app, http://localhost:5173")
    s = Settings(_env_file=None, **BASE)
    assert s.CORS_ORIGINS == ["https://a.netlify.app", "http://localhost:5173"]


def test_api_key_no_se_imprime() -> None:
    s = Settings(_env_file=None, **{**BASE, "INTERNAL_API_KEY": "clave-super-secreta"})
    assert "clave-super-secreta" not in repr(s)
    assert s.INTERNAL_API_KEY.get_secret_value() == "clave-super-secreta"
