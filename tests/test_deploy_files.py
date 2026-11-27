"""Archivos de despliegue: render.yaml sin secretos, .env fuera de git, .env.example completo."""

import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")  # PyYAML llega con uvicorn[standard]

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_VARS = {
    "ENV",
    "INTERNAL_API_KEY",
    "FRONTEND_BASE_URL",
    "CORS_ORIGINS",
    "ALLOWED_TTL_MINUTES",
    "HOLD_TTL_MINUTES",
    "SEED_DEMO",
}


@pytest.fixture(scope="module")
def blueprint() -> dict:
    return yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def web(blueprint: dict) -> dict:
    [service] = blueprint["services"]
    return service


def env_vars(web: dict) -> dict[str, dict]:
    return {v["key"]: v for v in web["envVars"]}


def test_web_service_gratis_en_virginia(web: dict) -> None:
    assert (web["type"], web["runtime"], web["plan"], web["region"]) == (
        "web",
        "python",
        "free",
        "virginia",
    )
    assert web["healthCheckPath"] == "/health"
    assert "uv sync --frozen --no-dev" in web["buildCommand"]
    assert web["startCommand"] == ".venv/bin/python -m scripts.start"


def test_postgres_16_gratis_en_virginia(blueprint: dict) -> None:
    [db] = blueprint["databases"]
    assert (db["plan"], db["region"], str(db["postgresMajorVersion"])) == ("free", "virginia", "16")


def test_database_url_viene_de_la_base(blueprint: dict, web: dict) -> None:
    [db] = blueprint["databases"]
    ref = env_vars(web)["DATABASE_URL"]["fromDatabase"]
    assert ref == {"name": db["name"], "property": "connectionString"}


def test_estan_todas_las_variables(web: dict) -> None:
    assert REQUIRED_VARS <= set(env_vars(web))


def test_ningun_secreto_escrito_en_el_blueprint(web: dict) -> None:
    v = env_vars(web)
    assert v["INTERNAL_API_KEY"] == {"key": "INTERNAL_API_KEY", "generateValue": True}
    for key in ("FRONTEND_BASE_URL", "CORS_ORIGINS"):
        assert v[key].get("sync") is False and "value" not in v[key]


def test_python_312_fijado() -> None:
    # Render toma .python-version (sin parche = último 3.12); su defecto actual es 3.14.
    assert (ROOT / ".python-version").read_text(encoding="utf-8").strip() == "3.12"


def test_env_en_gitignore_y_no_versionado() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignored
    assert "!.env.example" in ignored
    tracked = subprocess.run(  # noqa: S603, S607 - comando fijo
        ["git", "ls-files", ".env", ".env.*"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    assert ".env" not in tracked


def test_env_example_documenta_todas_las_variables_sin_secretos() -> None:
    values = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    assert REQUIRED_VARS | {"DATABASE_URL"} <= set(values)
    assert values["INTERNAL_API_KEY"] == "change-me"
