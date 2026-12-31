import pytest
import pyotp

from src.database.models import Role
from src.security.two_factor import TwoFactorService
from src.security.user_service import UserService
from src.services.feedback_services import FeedbackService
from src.services.resume_history_service import ResumeHistoryService


def test_register_encrypts_pii(app):
    with app.app_context():
        user = UserService().register(
            email='test.phase3@example.com',
            password='SecurePass123!',
            name='Test User',
            contact='+8801000000000',
        )

        assert 'test.phase3' not in user.email_encrypted


def test_authentication_accepts_correct_and_rejects_wrong_password(app):
    with app.app_context():
        service = UserService()
        service.register(email='auth@example.com', password='SecurePass123!')

        assert service.authenticate('auth@example.com', 'SecurePass123!') is not None
        assert service.authenticate('auth@example.com', 'wrongpass') is None


def test_banned_user_cannot_authenticate(app):
    with app.app_context():
        service = UserService()
        user = service.register(email='banned@example.com', password='SecurePass123!')
        service.ban_user(user.id)

        assert service.authenticate('banned@example.com', 'SecurePass123!') is None


def test_ban_and_unban_reject_unknown_users(app):
    with app.app_context():
        service = UserService()

        for operation in (service.ban_user, service.unban_user):
            with pytest.raises(ValueError, match='User not found'):
                operation(99999)


def test_2fa_setup_and_verification(app):
    with app.app_context():
        user = UserService().register(
            email='tfa@example.com',
            password='SecurePass123!',
        )
        service = TwoFactorService()
        setup = service.setup_2fa(user, 'tfa@example.com')

        code = pyotp.TOTP(setup['secret']).now()
        assert service.confirm_and_enable(user, code) is True
        assert user.is_2fa_enabled is True


def test_2fa_rejects_invalid_code(app):
    with app.app_context():
        user = UserService().register(
            email='tfa-invalid@example.com',
            password='SecurePass123!',
        )
        service = TwoFactorService()
        service.setup_2fa(user, 'tfa-invalid@example.com')

        assert service.confirm_and_enable(user, 'not-a-code') is False
        assert user.is_2fa_enabled is False


def test_resume_version_comparison(app):
    with app.app_context():
        user = UserService().register(
            email='history@example.com',
            password='SecurePass123!',
        )
        history = ResumeHistoryService()
        first = history.save_version(user.id, 'resume_v1.pdf', ['Python', 'SQL'])
        second = history.save_version(
            user.id,
            'resume_v2.pdf',
            ['Python', 'SQL', 'Docker'],
        )

        comparison = history.compare_versions(
            user.id,
            first.version_number,
            second.version_number,
        )
        assert 'Docker' in comparison['gained_skills']


def test_feedback_accuracy_report(app):
    with app.app_context():
        user = UserService().register(
            email='feedback@example.com',
            password='SecurePass123!',
        )
        version = ResumeHistoryService().save_version(
            user.id,
            'resume.pdf',
            ['Docker', 'Python'],
        )
        feedback = FeedbackService()
        feedback.record_feedback(user.id, version.id, 'Docker', True)
        feedback.record_feedback(user.id, version.id, 'Python', False)

        report = feedback.get_skill_accuracy_report()
        assert len(report) == 2
        assert {entry['skill'] for entry in report} == {'Docker', 'Python'}


def test_rbac_role_separation(app):
    with app.app_context():
        service = UserService()
        admin = service.register(
            email='admin@example.com',
            password='AdminPass123!',
            role=Role.ADMIN,
        )
        user = service.register(email='user@example.com', password='UserPass123!')

        assert admin.is_admin()
        assert not user.is_admin()


def test_admin_route_requires_admin_role(client, app):
    with app.app_context():
        UserService().register(
            email='regular@example.com',
            password='UserPass123!',
        )

    login_response = client.post(
        '/auth/login',
        json={'email': 'regular@example.com', 'password': 'UserPass123!'},
    )
    assert login_response.status_code == 200

    response = client.get('/auth/admin/users')
    assert response.status_code == 403


def test_banning_user_invalidates_existing_session(client, app):
    with app.app_context():
        service = UserService()
        user = service.register(
            email='banned-session@example.com',
            password='SecurePass123!',
        )
        user_id = user.id

    login_response = client.post(
        '/auth/login',
        json={'email': 'banned-session@example.com', 'password': 'SecurePass123!'},
    )
    assert login_response.status_code == 200

    with app.app_context():
        UserService().ban_user(user_id)

    response = client.get('/auth/profile')
    assert response.status_code != 200


def test_admin_cannot_ban_self(client, app):
    with app.app_context():
        admin = UserService().register(
            email='admin-self@example.com',
            password='AdminPass123!',
            role=Role.ADMIN,
        )
        admin_id = admin.id

    client.post(
        '/auth/login',
        json={'email': 'admin-self@example.com', 'password': 'AdminPass123!'},
    )
    response = client.post(f'/auth/admin/users/{admin_id}/ban')

    assert response.status_code == 400
