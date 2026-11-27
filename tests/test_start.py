"""scripts/start.py: migraciones → seed (solo si SEED_DEMO=true) → uvicorn en 0.0.0.0:$PORT."""

import pytest

from scripts import start
from tests.conftest import make_test_settings


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def migrate(self) -> None:
        self.calls.append(("migrate",))

    def seed(self) -> None:
        self.calls.append(("seed",))

    def serve(self, host: str, port: int) -> None:
        self.calls.append(("serve", host, port))


def run(seed_demo: bool, environ: dict[str, str]) -> list[tuple]:
    rec = Recorder()
    start.main(
        settings=make_test_settings(SEED_DEMO=seed_demo),
        environ=environ,
        migrate=rec.migrate,
        seed=rec.seed,
        serve=rec.serve,
    )
    return rec.calls


def test_con_seed_demo_migra_siembra_y_arranca_en_el_puerto_de_render() -> None:
    assert run(True, {"PORT": "10000"}) == [("migrate",), ("seed",), ("serve", "0.0.0.0", 10000)]


def test_sin_seed_demo_no_siembra() -> None:
    assert run(False, {"PORT": "10000"}) == [("migrate",), ("serve", "0.0.0.0", 10000)]


def test_sin_port_usa_8000() -> None:
    assert run(False, {})[-1] == ("serve", "0.0.0.0", 8000)


def test_si_la_migracion_falla_no_arranca() -> None:
    rec = Recorder()

    def broken() -> None:
        raise RuntimeError("migración rota")

    with pytest.raises(RuntimeError):
        start.main(
            settings=make_test_settings(SEED_DEMO=True),
            environ={"PORT": "1"},
            migrate=broken,
            seed=rec.seed,
            serve=rec.serve,
        )
    assert rec.calls == []


def test_port_invalido_falla_con_mensaje_claro() -> None:
    with pytest.raises(SystemExit, match="PORT"):
        run(False, {"PORT": "abc"})
