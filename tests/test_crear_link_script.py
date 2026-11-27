"""scripts/crear_link.py: sin red; se inyecta un `opener` falso en lugar de urlopen."""

import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from scripts.crear_link import CrearLinkError, crear_link, main, read_env_file, resolve_api_key

OK = {
    "url": "http://localhost:5173/agendar/tok123",
    "expiresAt": "2026-11-27T18:00:00Z",
    "sessionId": "0b7c2f0e-8a54-4a3e-9d55-0d6f7a5b1e11",
}


class FakeResponse(io.BytesIO):
    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FakeOpener:
    def __init__(self, payload: dict | None = None, error: Exception | None = None) -> None:
        self.payload = payload or OK
        self.error = error
        self.requests: list[urllib.request.Request] = []

    def __call__(self, req: urllib.request.Request, timeout: float) -> FakeResponse:
        self.requests.append(req)
        if self.error:
            raise self.error
        return FakeResponse(json.dumps(self.payload).encode())


def http_error(code: int, body: dict | str) -> urllib.error.HTTPError:
    raw = body if isinstance(body, str) else json.dumps(body)
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(raw.encode()))  # type: ignore[arg-type]


def test_envia_post_con_api_key_y_cuerpo_camel_case() -> None:
    opener = FakeOpener()
    data = crear_link(
        "http://localhost:8000/",
        "mi-key",
        cups_code="890201",
        ttl_minutes=2,
        external_ref="demo",
        opener=opener,
    )
    assert data == OK
    [req] = opener.requests
    assert req.full_url == "http://localhost:8000/v1/booking-links"
    assert req.get_method() == "POST"
    assert req.get_header("X-api-key") == "mi-key"
    assert req.get_header("Content-type") == "application/json"
    assert json.loads(req.data) == {"cupsCode": "890201", "ttlMinutes": 2, "externalRef": "demo"}


def test_omite_campos_opcionales() -> None:
    opener = FakeOpener()
    crear_link("http://h", "k", cups_code="890201", opener=opener)
    assert json.loads(opener.requests[0].data) == {"cupsCode": "890201"}


def test_error_de_la_api_muestra_reason_code() -> None:
    opener = FakeOpener(
        error=http_error(422, {"reasonCode": "TTL_NOT_ALLOWED", "message": "Usa 15 o 30."})
    )
    with pytest.raises(CrearLinkError, match="422 TTL_NOT_ALLOWED: Usa 15 o 30."):
        crear_link("http://h", "k", cups_code="890201", ttl_minutes=2, opener=opener)


def test_error_de_validacion_muestra_los_campos() -> None:
    opener = FakeOpener(
        error=http_error(
            422,
            {
                "status": 422,
                "reasonCode": "VALIDATION_ERROR",
                "message": "Algunos datos de la solicitud no son válidos.",
                "data": {
                    "errors": [{"field": "body.ttlMinutes", "type": "int_parsing", "message": "x"}]
                },
            },
        )
    )
    with pytest.raises(CrearLinkError, match=r"422 VALIDATION_ERROR: .*body\.ttlMinutes"):
        crear_link("http://h", "k", cups_code="890201", opener=opener)


def test_error_sin_json() -> None:
    opener = FakeOpener(error=http_error(502, "<html>Bad Gateway</html>"))
    with pytest.raises(CrearLinkError, match="HTTP 502"):
        crear_link("http://h", "k", cups_code="890201", opener=opener)


def test_servidor_caido_sugiere_levantarlo() -> None:
    opener = FakeOpener(error=urllib.error.URLError(ConnectionRefusedError()))
    with pytest.raises(CrearLinkError, match="uvicorn"):
        crear_link("http://localhost:8000", "k", cups_code="890201", opener=opener)


@pytest.mark.parametrize("url", ["ftp://h", "file:///etc/passwd", "localhost:8000"])
def test_rechaza_esquemas_que_no_son_http(url: str) -> None:
    with pytest.raises(CrearLinkError, match="http"):
        crear_link(url, "k", cups_code="890201", opener=FakeOpener())


def test_lee_env_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        '# comentario\nINTERNAL_API_KEY="desde-archivo"\nOTRA = valor \n\nRARO\n', encoding="utf-8"
    )
    assert read_env_file(env) == {"INTERNAL_API_KEY": "desde-archivo", "OTRA": "valor"}
    assert read_env_file(tmp_path / "no-existe") == {}


def test_prioridad_de_la_api_key(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("INTERNAL_API_KEY=archivo\n", encoding="utf-8")
    assert resolve_api_key("flag", {"INTERNAL_API_KEY": "var"}, env) == "flag"
    assert resolve_api_key(None, {"INTERNAL_API_KEY": "var"}, env) == "var"
    assert resolve_api_key(None, {}, env) == "archivo"
    with pytest.raises(CrearLinkError, match="API key"):
        resolve_api_key(None, {}, tmp_path / "no-existe")


def test_main_imprime_solo_la_url_en_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = FakeOpener()
    code = main(
        ["--ttl", "2", "--ref", "demo"],
        environ={"INTERNAL_API_KEY": "clave-secreta-xyz"},
        opener=opener,
        env_file=tmp_path / "no-existe",
    )
    out, err = capsys.readouterr()
    assert code == 0
    assert out == OK["url"] + "\n"
    assert "2026-11-27T18:00:00Z" in err
    assert "clave-secreta-xyz" not in out + err  # la API key no se imprime
    assert opener.requests[0].full_url == "http://localhost:8000/v1/booking-links"


def test_main_usa_api_base_url_del_entorno(tmp_path: Path) -> None:
    opener = FakeOpener()
    main(
        [],
        environ={"INTERNAL_API_KEY": "k", "API_BASE_URL": "https://demo.example.com"},
        opener=opener,
        env_file=tmp_path / "x",
    )
    assert opener.requests[0].full_url == "https://demo.example.com/v1/booking-links"


def test_main_devuelve_1_y_explica_el_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opener = FakeOpener(error=http_error(401, {"reasonCode": "INVALID_API_KEY", "message": "x"}))
    code = main([], environ={"INTERNAL_API_KEY": "k"}, opener=opener, env_file=tmp_path / "x")
    out, err = capsys.readouterr()
    assert code == 1
    assert out == ""
    assert "INVALID_API_KEY" in err
