"""Единое представление ошибок HTTP без исходных значений запроса."""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException


async def request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = []
    for error in exc.errors():
        location = error.get("loc", ())
        column = str(location[-1]) if location else None
        errors.append(
            {
                "level": "critical",
                "code": "invalid_request",
                "message": "Обязательное поле отсутствует или имеет недопустимое значение.",
                "row": None,
                "column": column,
            }
        )
    return JSONResponse(status_code=422, content={"errors": errors})


async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
    code = exc.headers.get("X-Pilot-Error", "http_error") if exc.headers else "http_error"
    messages = {
        "collection_disabled": "Сбор тестовых данных выключен.",
        "forbidden": "Недостаточно прав.",
        "not_found": "Запрошенный ресурс не найден.",
        "invalid_request": "Параметры запроса имеют недопустимое значение.",
        "export_too_large": "Размер выгрузки превышает допустимый лимит.",
        "report_not_ready": "Результат для оценки недоступен.",
        "collection_overloaded": "Сбор событий временно перегружен.",
        "http_error": "Не удалось обработать запрос.",
    }
    message = messages.get(code, messages["http_error"])
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "errors": [
                {
                    "level": "critical",
                    "code": code,
                    "message": message,
                    "row": None,
                    "column": None,
                }
            ]
        },
        headers=exc.headers,
    )
