import os
from urllib.parse import urlparse

from cryptography.fernet import Fernet
from dotenv import load_dotenv

load_dotenv()

DEV_DEFAULT_SECRET = 'dev-key-change-in-production'
DEV_DEFAULT_JWT_SECRET = 'jwt-dev-key-change'


class Config:
    ENV = os.environ.get('FLASK_ENV', 'development').lower()

    SECRET_KEY = os.environ.get('SECRET_KEY', DEV_DEFAULT_SECRET)
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY', DEV_DEFAULT_JWT_SECRET)

    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL', 'postgresql://skillgap_user:password@localhost/skillgap_dev'
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    JWT_ACCESS_TOKEN_EXPIRES = 3600
    UPLOAD_FOLDER = 'data/uploads'
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024

    FERNET_KEY = os.environ.get('FERNET_KEY')
    REDIS_URL = os.environ.get('REDIS_URL')

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = ENV == 'production'
    PERMANENT_SESSION_LIFETIME = 3600


def validate_production_config(app):
    if app.config.get('ENV') != 'production':
        return

    errors = []
    secret_key = app.config.get('SECRET_KEY') or ''
    if not secret_key or secret_key == DEV_DEFAULT_SECRET:
        errors.append("SECRET_KEY is missing or still uses the development default.")
    elif len(secret_key.encode('utf-8')) < 32:
        errors.append("SECRET_KEY must be at least 32 bytes long.")

    jwt_secret_key = app.config.get('JWT_SECRET_KEY') or ''
    if not jwt_secret_key or jwt_secret_key == DEV_DEFAULT_JWT_SECRET:
        errors.append("JWT_SECRET_KEY is missing or still uses the development default.")
    elif len(jwt_secret_key.encode('utf-8')) < 32:
        errors.append("JWT_SECRET_KEY must be at least 32 bytes long.")

    fernet_key = app.config.get('FERNET_KEY')
    if not fernet_key:
        errors.append("FERNET_KEY is not set.")
    else:
        try:
            Fernet(fernet_key.encode('ascii'))
        except (UnicodeError, ValueError, TypeError):
            errors.append("FERNET_KEY is not a valid Fernet key.")

    database_uri = str(app.config.get('SQLALCHEMY_DATABASE_URI') or '').strip()
    if not database_uri:
        errors.append("DATABASE_URL is not set.")
    else:
        parsed_database_uri = urlparse(database_uri)
        if (
            parsed_database_uri.scheme.startswith('sqlite')
            or parsed_database_uri.hostname in {'localhost', '127.0.0.1', '::1'}
        ):
            errors.append("DATABASE_URL must point to a non-local production database.")

    if errors:
        raise RuntimeError(
            "Refusing to start in production with unsafe config:\n"
            + "\n".join(f"  - {error}" for error in errors)
        )
