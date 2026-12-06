"""CLI без БД: ввод getpass, маршрутизация команд и отсутствие утечек."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.config import AuthSettings
from app.models import UserRole
from app.scripts import create_admin, user_admin
from app.services.account_admin import AccountAdminError, normalize_login
from app.services.audit import CliAuditDetails
from app.services.passwords import PasswordService


class FakeAdmin:
    def __init__(self) -> None:
        self.passwords = PasswordService(AuthSettings(hashing_profile="test"))
        self.calls: list[tuple] = []
        self.fail = False

    def create(
        self, login: str, password: str, role: UserRole = UserRole.SECRETARY, **kwargs: bool
    ) -> object:
        self.calls.append(("create", login, role, kwargs))
        if self.fail:
            raise AccountAdminError("admin_exists", "Администратор уже существует.")
        self.passwords.validate_policy(password)
        return uuid4()

    def record_failure(self, *args: object) -> None:
        self.calls.append(("failure", *args))

    def set_active(self, identifier: object, *, active: bool) -> None:
        self.calls.append(("active", identifier, active))

    def reset_password(self, identifier: object, password: str) -> None:
        self.passwords.validate_policy(password)
        self.calls.append(("reset", identifier))


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch) -> FakeAdmin:
    service = FakeAdmin()
    monkeypatch.setattr(create_admin, "build_service", lambda: service)
    monkeypatch.setattr(user_admin, "build_service", lambda: service)
    return service


def test_bootstrap_getpass_twice_no_secrets_in_output(
    cli: FakeAdmin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    secret = "synthetic phrase not for production"
    prompts = []

    def read(prompt: str) -> str:
        prompts.append(prompt)
        return secret

    monkeypatch.setattr(create_admin.getpass, "getpass", read)
    monkeypatch.setattr("builtins.input", lambda prompt: "Synthetic.Admin")
    assert create_admin.main([]) == 0
    assert len(prompts) == 2
    output = capsys.readouterr()
    assert bool(secret not in output.out + output.err)
    assert "argon2" not in output.out + output.err
    assert cli.calls[0][3] == {"bootstrap": True, "allow_existing_admin": False}


def test_bootstrap_refusal_and_explicit_flag(
    cli: FakeAdmin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    cli.fail = True
    monkeypatch.setattr(
        create_admin.getpass, "getpass", lambda prompt: "synthetic phrase test only"
    )
    assert create_admin.main(["admin"]) == 1
    cli.fail = False
    assert create_admin.main(["other.admin", "--allow-existing-admin"]) == 0
    assert cli.calls[-1][3]["allow_existing_admin"]
    assert "argon2" not in capsys.readouterr().out


def test_mismatched_password_and_no_tty_audited(
    cli: FakeAdmin, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    answers = iter(["synthetic first password", "synthetic second password"])
    monkeypatch.setattr(create_admin.getpass, "getpass", lambda prompt: next(answers))
    assert create_admin.main(["admin"]) == 1
    assert cli.calls == [("failure", "account.created", "bootstrap")]

    def no_tty(prompt: str) -> str:
        raise create_admin.getpass.GetPassWarning()

    monkeypatch.setattr(create_admin.getpass, "getpass", no_tty)
    assert create_admin.main(["admin"]) == 1
    assert len(cli.calls) == 2
    assert "synthetic" not in capsys.readouterr().err


def test_generated_password_shown_once_after_success_only(
    cli: FakeAdmin, capsys: pytest.CaptureFixture
) -> None:
    assert user_admin.main(["create", "synthetic.user"]) == 0
    output = capsys.readouterr()
    secret = output.out.split("один раз): ")[1].strip()
    assert len(secret) == 32
    assert output.out.count(secret) == 1
    assert not output.err
    cli.fail = True
    assert user_admin.main(["create", "synthetic.user"]) == 1
    output = capsys.readouterr()
    assert "один раз" not in output.out + output.err
    assert "argon2" not in output.out + output.err


def test_activate_deactivate_reset(cli: FakeAdmin, capsys: pytest.CaptureFixture) -> None:
    identifier = uuid4()
    assert user_admin.main(["deactivate", str(identifier)]) == 0
    assert cli.calls[-1] == ("active", identifier, False)
    assert user_admin.main(["activate", str(identifier)]) == 0
    assert cli.calls[-1] == ("active", identifier, True)
    assert user_admin.main(["reset-password", str(identifier)]) == 0
    assert cli.calls[-1] == ("reset", identifier)
    assert capsys.readouterr().out.count("один раз") == 1


@pytest.mark.parametrize(
    "argv", [["admin", "--password", "synthetic"], ["admin", "--password-env", "SYNTHETIC"]]
)
def test_no_password_flags(cli: FakeAdmin, argv: list[str], capsys: pytest.CaptureFixture) -> None:
    with pytest.raises(SystemExit):
        create_admin.main(argv)
    assert not cli.calls
    assert "synthetic" not in capsys.readouterr().err


@pytest.mark.parametrize("login", ["юзер", "Kelvin", "a b", "a", "a" * 65])
def test_login_policy(login: str) -> None:
    with pytest.raises(AccountAdminError):
        normalize_login(login)
    assert normalize_login("Synthetic.User") == "synthetic.user"


def test_audit_details_reject_arbitrary_data() -> None:
    with pytest.raises(ValidationError):
        CliAuditDetails(reason="create", password="synthetic")
    with pytest.raises(ValidationError):
        CliAuditDetails(reason="not-a-code")
