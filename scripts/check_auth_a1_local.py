"""Запуск проверок в копии без .env/certs и с синтетическим окружением.

Не запускает Docker. Не импортирует app до перехода в изолированную копию.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def excluded(directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name.startswith(".")
        and name not in {".github", ".gitignore", ".dockerignore", ".env.example"}
        or name
        in {
            "certs",
            ".git",
            ".venv",
            "venv",
            ".local",
            "node_modules",
            "__pycache__",
            ".pytest_cache",
            ".ruff_cache",
            ".DS_Store",
        }
        or name.startswith(".env")
        and name != ".env.example"
        or Path(directory, name).is_symlink()
    }


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    python = str(Path(sys.executable).absolute())
    # A whitelist, never a dump/copy of the caller's environment or credentials.
    environment = {
        "PATH": os.defpath,
        "LANG": "en_US.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "POSTGRES_PASSWORD": "synthetic-unused-local-test",
        "RUN_POSTGRES_TESTS": "0",
        "AI_MODE": "template",
    }
    with tempfile.TemporaryDirectory(prefix="auth-a1-check-") as directory:
        isolated = Path(directory) / "project"
        shutil.copytree(root, isolated, ignore=excluded)
        commands = [
            [python, "-m", "ruff", "check", "app", "tests", "alembic", "scripts"],
            [python, "-m", "ruff", "format", "--check", "app", "tests", "alembic", "scripts"],
            [python, "-m", "pytest", "-q", "--tb=short", *sys.argv[1:]],
        ]
        result = 0
        for command in commands:
            completed = subprocess.run(command, cwd=isolated, env=environment, check=False)
            result = max(result, completed.returncode)
        return result


if __name__ == "__main__":
    raise SystemExit(main())
