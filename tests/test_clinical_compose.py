"""Validate the Compose merge without starting containers or loading local credentials."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENV_PREFIXES = ("AI_", "AUTH_", "COMPOSE_", "GIGACHAT_", "POSTGRES_", "RAG_", "WEB_")


@pytest.fixture(scope="module")
def compose():
    for candidate in (["docker", "compose"], ["docker-compose"]):
        if not shutil.which(candidate[0]):
            continue
        version = subprocess.run([*candidate, "version"], capture_output=True, timeout=15)
        if version.returncode == 0:
            return candidate
    pytest.skip("Docker Compose is required to validate the merged YAML files")


@pytest.fixture
def render(compose, tmp_path):
    env_file = tmp_path / "empty.env"
    env_file.touch()
    env = {key: value for key, value in os.environ.items() if not key.startswith(ENV_PREFIXES)}
    env.update(
        POSTGRES_DB="compose_test",
        POSTGRES_USER="compose_test",
        POSTGRES_PASSWORD="placeholder",
        WEB_PORT="8080",
        AUTH_LOGIN_KEY_HASH_SECRET="synthetic-auth-key-for-compose-tests-32",
        AUTH_TRUSTED_ORIGINS='["http://localhost:8080"]',
        AI_BACKEND_REVISION="a" * 40,
        AI_LIBRARY_REVISION="b" * 40,
    )

    def config(*overlays, **overrides):
        cmd = [*compose, "--env-file", str(env_file), "-f", "docker-compose.yml"]
        for overlay in overlays:
            cmd.extend(("-f", overlay))
        result = subprocess.run(
            [*cmd, "config", "--format", "json"],
            cwd=ROOT,
            env=env | overrides,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=True,
        )
        return json.loads(result.stdout)["services"]

    return config


def test_base_compose_starts_without_clinical_rag(render):
    services = render()
    assert services["api"]["build"]["target"] == "template"
    assert services["api"]["environment"]["AI_MODE"] == "template"
    assert services["api"]["environment"]["AUTH_MODE"] == "accounts"
    assert services["web"]["build"]["args"]["VITE_AUTH_MODE"] == "accounts"
    assert "WEB_USER" not in services["web"].get("environment", {})
    assert "RAG_CLINICAL_DIR" not in services["api"]["environment"]
    assert "clinical-sync" not in services


def test_external_profile_requires_https_cookie_and_trusted_proxy(render):
    services = render(
        "docker-compose.external.yml",
        AUTH_TRUSTED_ORIGINS='["https://vrach.example.test"]',
        WEB_TLS_CERT="/run/secrets/vrach.crt",
        WEB_TLS_KEY="/run/secrets/vrach.key",
    )
    api, web = services["api"], services["web"]
    assert api["environment"]["AUTH_MODE"] == "accounts"
    assert api["environment"]["AUTH_COOKIE_SECURE"] == "true"
    assert api["environment"]["AUTH_SECURITY_HEADERS_PROFILE"] == "production"
    assert api["environment"]["FORWARDED_ALLOW_IPS"] == "172.30.0.2"
    assert api["networks"]["external_proxy"]["ipv4_address"] == "172.30.0.3"
    assert "default" in web["networks"]
    assert web["networks"]["external_proxy"]["ipv4_address"] == "172.30.0.2"
    assert len(web["ports"]) == 1
    assert web["ports"][0]["published"] == "8080"
    assert web["ports"][0]["target"] == 443
    mounts = {mount["target"]: mount for mount in web["volumes"]}
    assert mounts["/etc/nginx/tls/server.crt"]["read_only"]
    assert mounts["/etc/nginx/tls/server.key"]["read_only"]


@pytest.mark.parametrize("custom_paths", [False, True])
def test_clinical_overlay_shares_inputs_with_read_only_api(render, tmp_path, custom_paths):
    expected = {
        "RAG_CLINICAL_DIR": ("RAG_CLINICAL_HOST_DIR", "ai/.local/clinical-rag/managed"),
        "RAG_CLINICAL_REGISTRY": (
            "RAG_REGISTRY_SOURCE",
            ".local/official-inputs/grls/registry.json",
        ),
        "GIGACHAT_CA_BUNDLE_FILE": (
            "RAG_CLINICAL_CA_SOURCE",
            ".local/certs/russian_trusted_root_ca_pem.crt",
        ),
    }
    host_paths = {
        env: tmp_path / "directory with spaces" / Path(path).name if custom_paths else ROOT / path
        for env, path in expected.values()
    }
    services = render(
        "docker-compose.clinical.yml",
        AI_BUILD_TARGET="template",
        AI_MODE="template",
        GIGACHAT_CA_BUNDLE_FILE="/separate/ca.pem",
        **({env: str(path) for env, path in host_paths.items()} if custom_paths else {}),
    )
    api, sync = services["api"], services["clinical-sync"]
    assert api["build"]["target"] == sync["build"]["target"] == "ai-network"
    assert api["environment"]["AI_MODE"] == "network"
    assert api["environment"]["GIGACHAT_MODEL"] == "GigaChat-2-Pro"
    assert sync["environment"]["PYTHONPATH"] == "/app/ai/src"
    assert sync["command"] == ["python", "-m", "llm_rag.clinical_rag.sync", "--watch"]

    api_mounts = {mount["target"]: mount for mount in api["volumes"]}
    sync_mounts = {mount["target"]: mount for mount in sync["volumes"]}
    assert len(api_mounts) == len(sync_mounts) == 3
    for setting, (host_source, _) in expected.items():
        target = api["environment"][setting]
        assert target == sync["environment"][setting]
        assert api_mounts[target]["read_only"] is True
        assert sync_mounts[target].get("read_only", False) == (setting != "RAG_CLINICAL_DIR")
        for mount in (api_mounts[target], sync_mounts[target]):
            assert mount["type"] == "bind"
            assert Path(mount["source"]) == host_paths[host_source]
            assert mount.get("bind", {}).get("create_host_path", False) is False
