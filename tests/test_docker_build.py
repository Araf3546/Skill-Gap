"""
Sanity check that Dockerfile and docker-compose.yml are syntactically valid.
"""
import os

import yaml


def test_dockerfile_exists():
    assert os.path.exists("Dockerfile")


def test_docker_compose_is_valid_yaml():
    with open("docker-compose.yml") as f:
        config = yaml.safe_load(f)
    assert "services" in config
    assert "web" in config["services"]
    assert "db" in config["services"]
    assert "redis" in config["services"]


def test_render_blueprint_has_web_service_and_database():
    with open("render.yaml") as f:
        config = yaml.safe_load(f)

    web_service = config["services"][0]
    assert web_service["runtime"] == "docker"
    assert web_service["healthCheckPath"] == "/health"
    assert {entry["key"] for entry in web_service["envVars"]} >= {
        "FLASK_APP",
        "FLASK_ENV",
        "DATABASE_URL",
    }
    assert config["databases"][0]["name"] == "skillgap-db"


def test_dockerignore_excludes_env():
    with open(".dockerignore") as f:
        content = f.read()
    assert ".env" in content