"""scripts/capture_contract.py: configuración por entorno, redacción y chequeo del doc."""

import pytest

from scripts.capture_contract import (
    CaptureError,
    check_doc,
    load_config,
    main,
    redact,
)

LOCAL_DB = "postgresql+asyncpg://agenda:agenda@localhost:5432/agenda"


def test_lee_url_api_key_y_base_del_entorno() -> None:
    cfg = load_config(
        {
            "API_BASE_URL": "http://127.0.0.1:9000/",
            "INTERNAL_API_KEY": "k",
            "CAPTURE_DATABASE_URL": LOCAL_DB,
        }
    )
    assert cfg.base_url == "http://127.0.0.1:9000"
    assert cfg.api_key == "k"
    assert cfg.database_url == "postgresql://agenda:agenda@localhost:5432/agenda"  # sin +asyncpg


def test_valores_por_defecto() -> None:
    cfg = load_config({"INTERNAL_API_KEY": "k", "DATABASE_URL": LOCAL_DB})
    assert cfg.base_url == "http://localhost:8000"
    assert cfg.database_url.startswith("postgresql://agenda")


@pytest.mark.parametrize(
    ("environ", "match"),
    [
        ({"DATABASE_URL": LOCAL_DB}, "INTERNAL_API_KEY"),
        ({"INTERNAL_API_KEY": "k"}, "CAPTURE_DATABASE_URL"),
        (
            {"INTERNAL_API_KEY": "k", "DATABASE_URL": LOCAL_DB, "API_BASE_URL": "localhost:8000"},
            "http",
        ),
    ],
    ids=["sin-key", "sin-base", "url-sin-esquema"],
)
def test_configuracion_incompleta(environ: dict, match: str) -> None:
    with pytest.raises(CaptureError, match=match):
        load_config(environ)


def test_se_niega_a_tocar_una_base_remota() -> None:
    remote = "postgresql://u:p@dpg-x-a.virginia-postgres.render.com/agenda"
    with pytest.raises(CaptureError, match="CAPTURE_ALLOW_REMOTE"):
        load_config({"INTERNAL_API_KEY": "k", "CAPTURE_DATABASE_URL": remote})
    cfg = load_config(
        {"INTERNAL_API_KEY": "k", "CAPTURE_DATABASE_URL": remote, "CAPTURE_ALLOW_REMOTE": "true"}
    )
    assert "render.com" in cfg.database_url


def test_main_sin_configuracion_sale_con_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([], environ={}) == 2
    assert "INTERNAL_API_KEY" in capsys.readouterr().err


def test_redact_quita_tokens_y_api_key() -> None:
    text = '{"url": "http://f/agendar/TOK123", "k": "SECRETA"}'
    assert redact(text, ["TOK123"], "SECRETA") == (
        '{"url": "http://f/agendar/<token>", "k": "<INTERNAL_API_KEY>"}'
    )


CAPTURES = [
    {
        "case": "slots_200",
        "request": {"json": None},
        "body": {"slots": [{"a": 1}, {"a": 2}, {"a": 3}], "timezone": "America/Bogota"},
    },
    {"case": "hold_201", "request": {"json": {"professionalId": 1}}, "body": {"ok": True}},
    {"case": "hold_delete_204", "request": {"json": None}, "body": None},
]


def test_check_doc_acepta_bodies_listas_recortadas_cupos_y_requests() -> None:
    doc = "\n".join(
        f"```json\n{block}\n```"
        for block in [
            '{"ok": true}',
            '{"slots": [{"a": 1}, {"a": 2}], "timezone": "America/Bogota"}',
            '{"a": 3}',
            '{"professionalId": 1}',
        ]
    )
    assert check_doc(doc, CAPTURES) == []


def test_check_doc_ignora_el_valor_de_ids_fechas_y_segundos() -> None:
    """Cada captura trae ids, vencimientos y segundos nuevos: el doc no debe quedar inválido por
    eso, pero sí si cambia la forma o cualquier otro valor."""
    captures = [
        {
            "case": "hold_201",
            "request": {"json": None},
            "body": {
                "professionalId": 1,
                "holdExpiresAt": "2026-11-27T21:00:00Z",
                "holdRemainingSeconds": 300,
                "hold": {"holdRemainingSeconds": 299, "siteName": "Sede Principal"},
            },
        }
    ]
    same_shape = (
        '{"professionalId": 1, "holdExpiresAt": "2026-11-27T20:21:42Z", "holdRemainingSeconds": 1,'
        ' "hold": {"holdRemainingSeconds": 5, "siteName": "Sede Principal"}}'
    )
    other_value = same_shape.replace('"professionalId": 1', '"professionalId": 2')
    missing_key = '{"professionalId": 1, "holdRemainingSeconds": 1, "hold": null}'
    assert check_doc(f"```json\n{same_shape}\n```", captures) == []
    assert check_doc(f"```json\n{other_value}\n```", captures) == [other_value]
    assert check_doc(f"```json\n{missing_key}\n```", captures) == [missing_key]


def test_check_doc_reporta_ejemplos_inventados() -> None:
    doc = '```json\n{"ok": false}\n```\n```js\nno se revisa\n```'
    assert check_doc(doc, CAPTURES) == ['{"ok": false}']
