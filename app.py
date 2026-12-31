import os

from flask import Flask, jsonify, redirect, render_template, request, url_for
from flask_login import LoginManager
from flask_jwt_extended import JWTManager
from werkzeug.exceptions import HTTPException
from config import Config, validate_production_config
from src.database.models import db

login_manager = LoginManager()
jwt = JWTManager()

ERROR_MESSAGES = {
    401: "Please log in.",
    403: "You don't have permission to do that.",
    404: "Not found.",
    405: "Method not allowed.",
    413: "File too large (max 5 MB).",
}


def _wants_json():
    return request.path.startswith(('/api/', '/auth/'))


def create_app(config_overrides=None, create_tables=True):
    app = Flask(__name__)
    app.config.from_object(Config)
    if config_overrides:
        app.config.update(config_overrides)

    validate_production_config(app)

    db.init_app(app)
    login_manager.init_app(app)
    jwt.init_app(app)
    login_manager.login_view = 'auth.login'

    @login_manager.user_loader
    def load_user(user_id):
        from src.database.models import User
        user = db.session.get(User, int(user_id))
        return user if user and not user.is_banned else None

    @login_manager.unauthorized_handler
    def unauthorized():
        if _wants_json():
            return jsonify({"error": "Authentication required"}), 401
        return redirect(url_for('main.login_page'))

    from src.web.routes.auth_routes import auth_bp
    from src.web.routes.main_routes import main_bp
    from src.web.routes.analysis_routes import analysis_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(main_bp)
    app.register_blueprint(analysis_bp, url_prefix='/api')

    @app.errorhandler(HTTPException)
    def handle_http_error(error):
        message = ERROR_MESSAGES.get(error.code, error.name)
        if _wants_json():
            return jsonify({"error": message}), error.code
        return render_template(
            'error.html',
            code=error.code,
            message=message,
        ), error.code

    if create_tables:
        with app.app_context():
            db.create_all()
            from src.database.models import ensure_resume_version_column

            ensure_resume_version_column()

    from src.cli import register_cli
    register_cli(app)

    return app


if __name__ == '__main__':
    app = create_app()
    app.run(
        debug=app.config['ENV'] != 'production',
        port=int(os.environ.get('PORT', 5000))
    )