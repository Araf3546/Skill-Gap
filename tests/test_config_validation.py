import importlib

import pytest
from cryptography.fernet import Fernet
from flask import Flask


def _production_config(monkeypatch, secret='a-real-random-secret-with-32-bytes-minimum'):
    monkeypatch.setenv('FLASK_ENV', 'production')
    monkeypatch.setenv('SECRET_KEY', secret)
    monkeypatch.setenv('JWT_SECRET_KEY', 'another-real-jwt-secret-with-32-bytes-minimum')
    monkeypatch.setenv('FERNET_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('DATABASE_URL', 'postgresql://user:pass@prod-host/db')

    import config
    return importlib.reload(config)


def _app_for_config(config_module):
    app = Flask(__name__)
    app.config.from_object(config_module.Config)
    return app


def test_production_rejects_development_secret(monkeypatch):
    config = _production_config(monkeypatch, secret='dev-key-change-in-production')

    with pytest.raises(RuntimeError, match='SECRET_KEY'):
        config.validate_production_config(_app_for_config(config))


def test_production_rejects_short_secrets(monkeypatch):
    config = _production_config(monkeypatch, secret='short')

    with pytest.raises(RuntimeError, match='SECRET_KEY must be at least 32 bytes'):
        config.validate_production_config(_app_for_config(config))


def test_production_rejects_missing_or_invalid_secrets(monkeypatch):
    config = _production_config(monkeypatch)
    app = _app_for_config(config)
    app.config['JWT_SECRET_KEY'] = ''
    app.config['FERNET_KEY'] = 'not-a-fernet-key'

    with pytest.raises(RuntimeError) as error:
        config.validate_production_config(app)

    assert 'JWT_SECRET_KEY' in str(error.value)
    assert 'FERNET_KEY' in str(error.value)


def test_production_rejects_local_database(monkeypatch):
    config = _production_config(monkeypatch)
    app = _app_for_config(config)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///skillgap.db'

    with pytest.raises(RuntimeError, match='DATABASE_URL'):
        config.validate_production_config(app)


def test_production_accepts_valid_config_and_secure_cookies(monkeypatch):
    config = _production_config(monkeypatch)
    app = _app_for_config(config)

    config.validate_production_config(app)
    assert app.config['SESSION_COOKIE_SECURE'] is True


def test_development_skips_production_validation(monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'development')
    import config
    config = importlib.reload(config)
    app = _app_for_config(config)

    config.validate_production_config(app)
    assert app.config['SESSION_COOKIE_SECURE'] is False
