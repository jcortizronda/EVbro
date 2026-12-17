"""Error responses shared by the app and the admin console.

A request body that fails validation must answer 422, never 500. FastAPI's default handler echoes the offending `input` back, and
when that input is raw bytes (a multipart or binary body sent to a JSON route) the JSON encoding of the response itself fails and the
client gets a 500. The handler below drops `input` altogether: the client does not need its own body back, and a response never
mirrors what was sent.
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import i18n

_KEEP = ("type", "loc", "msg", "ctx")


# What a person reads instead of pydantic's English («Input should be less than or equal to 1000000»), in the language of the request.
# The pages show `msg` (QA audit of 27-11-2026, M3).
_NUMBER = ("int_parsing", "int_type", "float_parsing", "float_type", "decimal_parsing", "decimal_type", "int_from_float", "finite_number")
_DATE = ("date_parsing", "date_type", "datetime_parsing", "datetime_type", "date_from_datetime_parsing", "datetime_from_date_parsing",
         "time_parsing", "time_type")


def human_message(error: dict) -> str:
    kind, ctx = error.get("type", ""), error.get("ctx") or {}
    if kind == "missing":
        return i18n.translate("Falta un dato obligatorio.")
    if kind in ("less_than_equal", "less_than", "greater_than_equal", "greater_than"):
        limit = ctx.get("le", ctx.get("lt", ctx.get("ge", ctx.get("gt"))))
        text = {"less_than_equal": "Como mucho {p0}.", "less_than": "Tiene que ser menor que {p0}.",
                "greater_than_equal": "Como mínimo {p0}.", "greater_than": "Tiene que ser mayor que {p0}."}[kind]
        return i18n.translate(text, p0=limit)
    if kind == "string_too_long":
        return i18n.translate("Como mucho {p0} caracteres.", p0=ctx.get("max_length"))
    if kind == "string_too_short":
        return i18n.translate("Como mínimo {p0} caracteres.", p0=ctx.get("min_length"))
    if kind in _NUMBER:
        return i18n.translate("Tiene que ser un número.")
    if kind in _DATE:
        return i18n.translate("La fecha o la hora no es válida.")
    if kind in ("bool_parsing", "bool_type"):
        return i18n.translate("Tiene que ser sí o no.")
    if kind in ("literal_error", "enum"):
        return i18n.translate("Ese valor no está permitido.")
    if kind == "json_invalid":
        return i18n.translate("Los datos enviados no son válidos.")
    if kind == "value_error":                     # a validator of ours: its own (Spanish) text after pydantic's prefix
        msg = str(error.get("msg", ""))
        own = msg[len("value error, "):] if msg.lower().startswith("value error, ") else msg
        return i18n.translate(own) if own else i18n.translate("Hay un dato que no es válido.")
    return i18n.translate("Hay un dato que no es válido.")


def validation_error_response(exc: RequestValidationError) -> JSONResponse:
    errors = [{**{k: e[k] for k in _KEEP if k in e}, "msg": human_message(e)} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        return validation_error_response(exc)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Same answer as FastAPI's default handler, with a text `detail` translated to the language of the request
        (app.i18n): the routes keep raising their Spanish texts and the dictionaries do the rest."""
        detail = i18n.translate(exc.detail) if isinstance(exc.detail, str) else exc.detail
        return JSONResponse(status_code=exc.status_code, content={"detail": detail}, headers=getattr(exc, "headers", None))
