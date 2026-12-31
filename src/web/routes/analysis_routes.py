from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from src.database.models import Role
from src.services import analysis_service as svc
from src.services.analysis_service import AnalysisError
from src.services.feedback_services import FeedbackService
from src.services.resume_history_service import ResumeHistoryService
from src.web.routes.auth_routes import roles_required
from src.web.validators import ValidationError, json_object, parse_analysis_request

analysis_bp = Blueprint('analysis', __name__)


@analysis_bp.errorhandler(ValidationError)
def handle_validation_error(error):
    return jsonify({"error": error.message}), error.status


@analysis_bp.errorhandler(AnalysisError)
def handle_analysis_error(error):
    return jsonify({"error": error.message}), error.status


@analysis_bp.route('/analyze', methods=['POST'])
@login_required
def analyze():
    data = parse_analysis_request(request)
    analysis, from_cache = svc.run_analysis(current_user.id, **data)
    payload = svc.serialize_analysis(analysis)
    payload['from_cache'] = from_cache
    return jsonify(payload), 201


@analysis_bp.route('/analyses', methods=['GET'])
@login_required
def list_analyses():
    return jsonify(svc.list_analyses(current_user.id)), 200


@analysis_bp.route('/analyses/<int:analysis_id>', methods=['GET'])
@login_required
def get_analysis(analysis_id):
    analysis = svc.get_owned_analysis(analysis_id, current_user.id)
    if analysis is None:
        return jsonify({"error": "Analysis not found"}), 404
    return jsonify(svc.serialize_analysis(analysis)), 200


@analysis_bp.route('/history', methods=['GET'])
@login_required
def history():
    return jsonify(ResumeHistoryService().get_history(current_user.id)), 200


@analysis_bp.route('/history/compare', methods=['GET'])
@login_required
def compare_history():
    version_from = request.args.get('from', type=int)
    version_to = request.args.get('to', type=int)
    if version_from is None or version_to is None:
        raise ValidationError("Both 'from' and 'to' version numbers are required.")
    try:
        diff = ResumeHistoryService().compare_versions(
            current_user.id,
            version_from,
            version_to,
        )
    except ValueError:
        return jsonify({"error": "One or both versions were not found."}), 404
    return jsonify({"from": version_from, "to": version_to, **diff}), 200


@analysis_bp.route('/feedback', methods=['POST'])
@login_required
def submit_feedback():
    data = json_object(request)
    version_id = data.get('version_id')
    skill = data.get('skill')
    is_correct = data.get('is_correct')
    if (
        not isinstance(version_id, int)
        or isinstance(version_id, bool)
        or not isinstance(skill, str)
        or not isinstance(is_correct, bool)
    ):
        raise ValidationError(
            "version_id (integer), skill (string) and is_correct (boolean) are required."
        )
    svc.save_skill_feedback(current_user.id, version_id, skill, is_correct)
    return jsonify({"message": "Thanks, feedback saved."}), 200


@analysis_bp.route('/admin/feedback-report', methods=['GET'])
@roles_required(Role.ADMIN)
def feedback_report():
    return jsonify(FeedbackService().get_skill_accuracy_report()), 200
