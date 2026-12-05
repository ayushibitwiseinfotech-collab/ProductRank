
from pathlib import Path
import importlib

import pytest
from fastapi import FastAPI


# Resolve the project root from this test file.
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_project_root_exists():
    assert PROJECT_ROOT.exists()
    assert PROJECT_ROOT.is_dir()


def test_backend_app_directory_exists():
    assert (PROJECT_ROOT / "app").is_dir()


def test_agent_directory_exists():
    assert (PROJECT_ROOT / "app" / "agent").is_dir()


def test_main_entrypoint_exists():
    assert (PROJECT_ROOT / "app" / "main.py").is_file()


def test_api_directory_exists():
    assert (PROJECT_ROOT / "app" / "api").is_dir()


def test_shopify_directory_exists():
    assert (PROJECT_ROOT / "app" / "shopify").is_dir()


def test_main_module_imports():
    module = importlib.import_module("app.main")
    assert module is not None


def test_fastapi_application_exists():
    module = importlib.import_module("app.main")

    application = getattr(module, "app", None)

    assert application is not None
    assert isinstance(application, FastAPI)


def test_application_has_routes():
    module = importlib.import_module("app.main")

    application = module.app

    assert len(application.routes) > 0


def test_frontend_project_exists():
    frontend = PROJECT_ROOT.parent.parent

    assert frontend.is_dir()
    assert (frontend / "package.json").is_file()
    assert (frontend / "package-lock.json").is_file()
    assert (frontend / "vite.config.js").is_file()
    assert (frontend / "app" / "src").is_dir()
    assert (frontend / "shopify.app.toml").is_file()

def test_python_source_files_exist():
    app_directory = PROJECT_ROOT / "app"

    python_files = list(app_directory.rglob("*.py"))

    assert len(python_files) > 0


def test_project_configuration_exists():
    possible_files = [
        "requirements.txt",
        "pyproject.toml",
        "setup.py",
        ".env.example",
    ]

    found = any(
        (PROJECT_ROOT / filename).is_file()
        for filename in possible_files
    )

    assert found, "No recognized project configuration file found."
