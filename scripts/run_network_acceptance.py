"""Загрузить только подготовленный синтетический контроль; вывод без значений ячеек."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def digest(value: object) -> str:
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


def read_report(client: httpx.Client, identifier: str) -> dict:
    response = client.get(f"applications/{identifier}/ai-report")
    if response.status_code != 200:
        raise ValueError("AI_REPORT_NOT_SAVED")
    from app.schemas.ai_report import AIReport

    value = response.json()
    AIReport.model_validate(value)
    return value


def exercise(
    client: httpx.Client,
    folder: Path,
    *,
    reopen: bool,
    origin: str | None = None,
    csrf_token: str | None = None,
) -> None:
    state_path = folder / "state.json"
    if reopen:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        identifier = str(UUID(state["application_id"]))
    else:
        if state_path.exists():
            raise ValueError("STATE_EXISTS")
        case = json.loads((folder / "case.json").read_text(encoding="utf-8"))
        if case.get("schema_version") != "network-case.1" or case.get("synthetic") is not True:
            raise ValueError("NOT_SYNTHETIC")
        content = (folder / "control.xlsx").read_bytes()
        if sha256(content).hexdigest() != case["workbook_sha256"]:
            raise ValueError("WORKBOOK_CHANGED")
        headers = {}
        if origin is not None:
            headers["Origin"] = origin
        if csrf_token is not None:
            headers["X-CSRF-Token"] = csrf_token
        response = client.post(
            "applications",
            files={"file": ("synthetic-network-control.xlsx", content)},
            headers=headers,
        )
        if response.status_code != 201:
            raise ValueError("UPLOAD_FAILED")
        card = response.json()
        identifier = str(UUID(card["application"]["id"]))
        state = dict(schema_version="network-acceptance.1", application_id=identifier)
        # ID сохраняем даже при fallback: это позволяет безопасно проверить причины в БД.
        state_path.write_text(json.dumps(state), encoding="utf-8")
        if card["application"]["status"] != "analyzed":
            raise ValueError("ANALYSIS_FAILED")
        state["card_sha256"] = digest(card)

    report = read_report(client, identifier)
    if read_report(client, identifier) != report:
        raise ValueError("REPORT_CHANGED")
    card_response = client.get(f"applications/{identifier}")
    if card_response.status_code != 200 or digest(card_response.json()) != state["card_sha256"]:
        raise ValueError("CARD_CHANGED")
    if reopen and digest(report) != state["report_sha256"]:
        raise ValueError("REPORT_CHANGED")
    excel = client.get(f"applications/{identifier}/report.xlsx")
    if excel.status_code != 200:
        raise ValueError("EXCEL_FAILED")
    workbook = load_workbook(BytesIO(excel.content), read_only=True)
    try:
        if workbook.sheetnames != ["Сводка", "Препараты", "Предупреждения"]:
            raise ValueError("EXCEL_INVALID")
    finally:
        workbook.close()
    if not reopen:
        state["report_sha256"] = digest(report)
        state_path.write_text(json.dumps(state), encoding="utf-8")


def _response_json(response: httpx.Response, *, code: str) -> dict[str, object]:
    if response.status_code != 200:
        raise ValueError(code)
    try:
        value = response.json()
    except ValueError as error:
        raise ValueError(code) from error
    if not isinstance(value, dict):
        raise ValueError(code)
    return value


def authenticate(client: httpx.Client, *, origin: str, login: str, password: str) -> str:
    csrf_response = client.get("auth/csrf")
    csrf_payload = _response_json(csrf_response, code="AUTH_CSRF_FAILED")
    csrf_token = csrf_payload.get("csrf_token")
    if not isinstance(csrf_token, str) or not csrf_token:
        raise ValueError("AUTH_CSRF_FAILED")

    login_response = client.post(
        "auth/login",
        headers={"Origin": origin, "X-CSRF-Token": csrf_token},
        json={"login": login, "password": password},
    )
    login_payload = _response_json(login_response, code="AUTH_LOGIN_FAILED")
    user = login_payload.get("user")
    next_csrf = login_payload.get("csrf_token")
    if not isinstance(user, dict) or not isinstance(next_csrf, str) or not next_csrf:
        raise ValueError("AUTH_LOGIN_FAILED")

    if user.get("must_change_password"):
        new_password = os.environ.get("AUTH_NEW_PASSWORD", "")
        if not new_password:
            raise ValueError("AUTH_PASSWORD_CHANGE_REQUIRED")
        change_response = client.post(
            "auth/password/change",
            headers={"Origin": origin, "X-CSRF-Token": next_csrf},
            json={"current_password": password, "new_password": new_password},
        )
        change_payload = _response_json(change_response, code="AUTH_PASSWORD_CHANGE_FAILED")
        next_csrf = change_payload.get("csrf_token")
        changed_user = change_payload.get("user")
        if (
            not isinstance(changed_user, dict)
            or changed_user.get("must_change_password")
            or not isinstance(next_csrf, str)
            or not next_csrf
        ):
            raise ValueError("AUTH_PASSWORD_CHANGE_FAILED")
    return next_csrf


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case-dir", type=Path, default=ROOT / ".local/network-acceptance")
    parser.add_argument("--reopen", action="store_true")
    args = parser.parse_args(argv)
    logging.disable(logging.CRITICAL)
    try:
        url = os.environ.get("WEB_URL", "")
        parsed = urlsplit(url)
        login = os.environ.get("AUTH_LOGIN", "")
        password = os.environ.get("AUTH_PASSWORD", "")
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not login
            or not password
            or os.environ.get("AUTH_MODE", "accounts") != "accounts"
            or parsed.scheme == "http"
            and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
        ):
            raise ValueError("WEB_SETTINGS")
        with httpx.Client(
            base_url=url.rstrip("/") + "/",
            verify=True,
            follow_redirects=False,
            trust_env=False,
            timeout=330,
        ) as client:
            csrf_token = authenticate(client, origin=origin, login=login, password=password)
            exercise(
                client,
                args.case_dir,
                reopen=args.reopen,
                origin=origin,
                csrf_token=csrf_token,
            )
    except Exception:
        print(
            "Контроль не пройден: проверьте HTTP-доступ, "
            "сохранение отчёта и диагностические коды в БД."
        )
        return 1
    print(
        "Повторные GET карточки/AI-отчёта и Excel: OK."
        if args.reopen
        else "Синтетическая загрузка и чтение отчёта: OK. "
        "Модельные вызовы требуют проверки снимка/индекса."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
