from flask import Blueprint, jsonify, redirect, render_template, url_for
from flask_login import current_user, login_required

from src.database.models import Role
from src.web.routes.auth_routes import roles_required

main_bp = Blueprint('main', __name__)


@main_bp.route('/', methods=['GET'])
def index():
    return render_template('index.html')


@main_bp.route('/health', methods=['GET'])
def health():
    from src.cache.redis_client import cache

    return jsonify({
        "status": "ok",
        "redis": "connected" if cache.is_available else "unavailable (degraded mode)"
    }), 200


@main_bp.route('/login', methods=['GET'])
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for('main.analyze_page'))
    return render_template('login.html')


@main_bp.route('/register', methods=['GET'])
def register_page():
    if current_user.is_authenticated:
        return redirect(url_for('main.analyze_page'))
    return render_template('register.html')


@main_bp.route('/analyze', methods=['GET'])
@login_required
def analyze_page():
    return render_template('analyze.html')


@main_bp.route('/results/<int:analysis_id>', methods=['GET'])
@login_required
def results_page(analysis_id):
    return render_template('results.html', analysis_id=analysis_id)


@main_bp.route('/history', methods=['GET'])
@login_required
def history_page():
    return render_template('history.html')


@main_bp.route('/profile', methods=['GET'])
@login_required
def profile_page():
    return render_template('profile.html')


@main_bp.route('/admin', methods=['GET'])
@roles_required(Role.ADMIN)
def admin_page():
    return render_template('admin.html')
