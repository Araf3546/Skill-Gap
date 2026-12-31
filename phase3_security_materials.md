# Phase 3: Web App + Security (Days 9-16)

No plugins needed — just complete, runnable code below.

```bash
pip install flask flask-sqlalchemy flask-login flask-jwt-extended bcrypt pyotp cryptography qrcode python-dotenv
```

---

## DAY 9: Flask App Structure + Config

### `config.py`
```python
import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-key-change-in-production')
    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL', 'postgresql://skillgap_user:password@localhost/skillgap_dev'
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY', 'jwt-dev-key-change')
    JWT_ACCESS_TOKEN_EXPIRES = 3600  # 1 hour
    UPLOAD_FOLDER = 'data/uploads'
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024  # 5MB
    # Encryption key (Day 13 generates this)
    FERNET_KEY = os.environ.get('FERNET_KEY')
```

### `.env` (create this file, never commit it)
```
SECRET_KEY=change-this-to-random-string
JWT_SECRET_KEY=change-this-to-another-random-string
DATABASE_URL=postgresql://skillgap_user:password@localhost/skillgap_dev
FERNET_KEY=
```

### `app.py`
```python
from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_jwt_extended import JWTManager
from config import Config

db = SQLAlchemy()
login_manager = LoginManager()
jwt = JWTManager()

def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    db.init_app(app)
    login_manager.init_app(app)
    jwt.init_app(app)
    login_manager.login_view = 'auth.login'

    from src.web.routes.auth_routes import auth_bp
    from src.web.routes.main_routes import main_bp
    from src.web.routes.analysis_routes import analysis_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(main_bp)
    app.register_blueprint(analysis_bp, url_prefix='/api')

    with app.app_context():
        db.create_all()

    return app

if __name__ == '__main__':
    app = create_app()
    app.run(debug=True, port=5000)
```

### Day 9 Checkpoint
- [ ] `flask run` starts without error
- [ ] `.env` created and gitignored
- [ ] DB tables auto-created on startup

---

## DAY 10: Encryption + Key Management (Simplified)

### `src/security/encryption.py`
```python
from cryptography.fernet import Fernet
import os

class EncryptionService:
    """
    Symmetric encryption for user data at rest (profiles, PII).
    Uses Fernet (AES-128-CBC + HMAC under the hood) — simple, no manual
    key rotation infrastructure, key lives in env var.
    """
    def __init__(self, key: str = None):
        key = key or os.environ.get('FERNET_KEY')
        if not key:
            raise ValueError(
                "FERNET_KEY not set. Generate one with EncryptionService.generate_key()"
            )
        self.cipher = Fernet(key.encode() if isinstance(key, str) else key)

    @staticmethod
    def generate_key() -> str:
        """Run once, paste result into .env as FERNET_KEY"""
        return Fernet.generate_key().decode()

    def encrypt(self, plaintext: str) -> str:
        if plaintext is None:
            return None
        return self.cipher.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        if ciphertext is None:
            return None
        return self.cipher.decrypt(ciphertext.encode()).decode()

# One-time setup script
if __name__ == "__main__":
    key = EncryptionService.generate_key()
    print(f"Add this to your .env file:\nFERNET_KEY={key}")
```

**Run once:**
```bash
python -m src.security.encryption
# Copy the printed FERNET_KEY into .env
```

### `src/security/key_manager.py`
```python
import os
import json
from datetime import datetime, timedelta
from pathlib import Path

class KeyManager:
    """
    Simplified key management: tracks key metadata (creation date,
    version) so you know when manual rotation is due. Does NOT auto-rotate
    (that needs an HSM/vault in real production) — this is the MVP-appropriate
    version: visibility + a manual rotation procedure.
    """
    METADATA_FILE = Path("data/key_metadata.json")
    ROTATION_INTERVAL_DAYS = 180

    def __init__(self):
        self.METADATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not self.METADATA_FILE.exists():
            self._save_metadata({
                "current_version": 1,
                "created_at": datetime.utcnow().isoformat(),
                "history": []
            })

    def _load_metadata(self) -> dict:
        with open(self.METADATA_FILE) as f:
            return json.load(f)

    def _save_metadata(self, data: dict):
        with open(self.METADATA_FILE, 'w') as f:
            json.dump(data, f, indent=2)

    def is_rotation_due(self) -> bool:
        meta = self._load_metadata()
        created = datetime.fromisoformat(meta["created_at"])
        return datetime.utcnow() - created > timedelta(days=self.ROTATION_INTERVAL_DAYS)

    def record_rotation(self, new_version: int):
        meta = self._load_metadata()
        meta["history"].append({
            "version": meta["current_version"],
            "retired_at": datetime.utcnow().isoformat()
        })
        meta["current_version"] = new_version
        meta["created_at"] = datetime.utcnow().isoformat()
        self._save_metadata(meta)

    def status(self) -> dict:
        meta = self._load_metadata()
        return {
            "current_version": meta["current_version"],
            "created_at": meta["created_at"],
            "rotation_due": self.is_rotation_due(),
            "past_rotations": len(meta["history"])
        }

if __name__ == "__main__":
    km = KeyManager()
    print(km.status())
```

### Day 10 Checkpoint
- [ ] `FERNET_KEY` generated and in `.env`
- [ ] Encrypt/decrypt round-trip works
- [ ] Key metadata file tracks rotation due-date

---

## DAY 11: User Model (Encrypted Fields) + Password Hashing

### `src/database/models.py` (add to existing models file)
```python
from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from sqlalchemy import Column, Integer, String, DateTime, Boolean, Enum as SqlEnum
from datetime import datetime
import bcrypt
import enum

db = SQLAlchemy()

class Role(enum.Enum):
    USER = "user"
    ADMIN = "admin"

class User(db.Model, UserMixin):
    __tablename__ = 'users'

    id = Column(Integer, primary_key=True)
    # Plaintext lookup key (needed to query by email) — hashed separately below
    email_hash = Column(String(64), unique=True, nullable=False, index=True)
    # Encrypted actual PII — never stored in plaintext
    email_encrypted = Column(String(500), nullable=False)
    name_encrypted = Column(String(500), nullable=True)
    contact_encrypted = Column(String(500), nullable=True)

    password_hash = Column(String(255), nullable=False)  # bcrypt hash (has salt built in)

    role = Column(SqlEnum(Role), default=Role.USER, nullable=False)

    totp_secret_encrypted = Column(String(500), nullable=True)  # 2FA secret, encrypted
    is_2fa_enabled = Column(Boolean, default=False)

    created_at = Column(DateTime, default=datetime.utcnow)
    last_login = Column(DateTime, nullable=True)

    def set_password(self, plain_password: str):
        salt = bcrypt.gensalt(rounds=12)
        self.password_hash = bcrypt.hashpw(plain_password.encode(), salt).decode()

    def check_password(self, plain_password: str) -> bool:
        return bcrypt.checkpw(plain_password.encode(), self.password_hash.encode())

    def is_admin(self) -> bool:
        return self.role == Role.ADMIN

    def __repr__(self):
        return f"<User id={self.id} role={self.role.value}>"
```

### `src/security/user_service.py`
```python
import hashlib
from src.database.models import db, User, Role
from src.security.encryption import EncryptionService

class UserService:
    """
    All reads/writes of PII go through here — nothing else should touch
    email_encrypted / name_encrypted / contact_encrypted directly.
    """
    def __init__(self):
        self.crypto = EncryptionService()

    @staticmethod
    def _hash_email(email: str) -> str:
        # Deterministic hash used only for lookup (not for security, just indexing)
        return hashlib.sha256(email.lower().strip().encode()).hexdigest()

    def register(self, email: str, password: str, name: str = None,
                 contact: str = None, role: Role = Role.USER) -> User:
        email_hash = self._hash_email(email)
        if User.query.filter_by(email_hash=email_hash).first():
            raise ValueError("Email already registered")

        user = User(
            email_hash=email_hash,
            email_encrypted=self.crypto.encrypt(email),
            name_encrypted=self.crypto.encrypt(name) if name else None,
            contact_encrypted=self.crypto.encrypt(contact) if contact else None,
            role=role
        )
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        return user

    def authenticate(self, email: str, password: str) -> User | None:
        email_hash = self._hash_email(email)
        user = User.query.filter_by(email_hash=email_hash).first()
        if user and user.check_password(password) and not user.is_banned:
            return user
        return None

    def ban_user(self, user_id: int) -> User:
        user = User.query.get(user_id)
        if not user:
            raise ValueError("User not found")
        user.is_banned = True
        db.session.commit()
        return user

    def unban_user(self, user_id: int) -> User:
        user = User.query.get(user_id)
        if not user:
            raise ValueError("User not found")
        user.is_banned = False
        db.session.commit()
        return user

    def get_decrypted_profile(self, user: User) -> dict:
        return {
            "id": user.id,
            "email": self.crypto.decrypt(user.email_encrypted),
            "name": self.crypto.decrypt(user.name_encrypted) if user.name_encrypted else None,
            "contact": self.crypto.decrypt(user.contact_encrypted) if user.contact_encrypted else None,
            "role": user.role.value,
            "is_2fa_enabled": user.is_2fa_enabled
        }

    def update_profile(self, user: User, name: str = None, contact: str = None):
        if name is not None:
            user.name_encrypted = self.crypto.encrypt(name)
        if contact is not None:
            user.contact_encrypted = self.crypto.encrypt(contact)
        db.session.commit()
        return user
```

### Day 11 Checkpoint
- [ ] User registers, PII stored encrypted in DB (verify by checking raw DB row)
- [ ] Login authenticates correctly with bcrypt
- [ ] Profile decrypts correctly on read

---

## DAY 12: 2FA (TOTP)

### `src/security/two_factor.py`
```python
import pyotp
import qrcode
import io
import base64
from src.database.models import db, User
from src.security.encryption import EncryptionService

class TwoFactorService:
    def __init__(self):
        self.crypto = EncryptionService()

    def setup_2fa(self, user: User, account_email_plain: str) -> dict:
        """
        Generates a new TOTP secret, stores it encrypted, returns a QR code
        (base64 PNG) for the user to scan in Google Authenticator/Authy.
        """
        secret = pyotp.random_base32()
        user.totp_secret_encrypted = self.crypto.encrypt(secret)
        db.session.commit()

        uri = pyotp.totp.TOTP(secret).provisioning_uri(
            name=account_email_plain, issuer_name="SkillGap"
        )
        qr = qrcode.make(uri)
        buf = io.BytesIO()
        qr.save(buf, format='PNG')
        qr_base64 = base64.b64encode(buf.getvalue()).decode()

        return {"secret": secret, "qr_code_base64": qr_base64}

    def confirm_and_enable(self, user: User, code: str) -> bool:
        """Call after setup_2fa, once user enters a code from their app."""
        if self.verify_code(user, code):
            user.is_2fa_enabled = True
            db.session.commit()
            return True
        return False

    def verify_code(self, user: User, code: str) -> bool:
        if not user.totp_secret_encrypted:
            return False
        secret = self.crypto.decrypt(user.totp_secret_encrypted)
        totp = pyotp.TOTP(secret)
        return totp.verify(code, valid_window=1)  # allows 30s clock drift

    def disable_2fa(self, user: User):
        user.is_2fa_enabled = False
        user.totp_secret_encrypted = None
        db.session.commit()
```

### Day 12 Checkpoint
- [ ] QR code generated, scannable by Google Authenticator
- [ ] Code from app verifies correctly
- [ ] Wrong code rejected

---

## DAY 13: Login/Register Routes + RBAC + Secure Sessions

### `src/web/routes/auth_routes.py`
```python
from flask import Blueprint, request, jsonify, session
from flask_login import login_user, logout_user, login_required, current_user
from flask_jwt_extended import create_access_token
from functools import wraps
from src.security.user_service import UserService
from src.security.two_factor import TwoFactorService
from src.database.models import Role

auth_bp = Blueprint('auth', __name__)
user_service = UserService()
tfa_service = TwoFactorService()

def roles_required(*roles):
    """RBAC decorator — restricts route to given roles."""
    def decorator(f):
        @wraps(f)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                return jsonify({"error": "Insufficient permissions"}), 403
            return f(*args, **kwargs)
        return wrapped
    return decorator

@auth_bp.route('/register', methods=['POST'])
def register():
    data = request.get_json()
    required = ['email', 'password']
    if not all(k in data for k in required):
        return jsonify({"error": "email and password required"}), 400
    if len(data['password']) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400

    try:
        user = user_service.register(
            email=data['email'],
            password=data['password'],
            name=data.get('name'),
            contact=data.get('contact')
        )
        return jsonify({"message": "Registered successfully", "user_id": user.id}), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 409

@auth_bp.route('/login', methods=['POST'])
def login():
    data = request.get_json()
    user = user_service.authenticate(data.get('email', ''), data.get('password', ''))
    if not user:
        return jsonify({"error": "Invalid credentials"}), 401

    # Step 1 passed. If 2FA enabled, require second factor before full login.
    if user.is_2fa_enabled:
        session['pending_2fa_user_id'] = user.id
        session.permanent = False
        return jsonify({"message": "2FA code required", "requires_2fa": True}), 200

    return _finalize_login(user)

@auth_bp.route('/verify-2fa', methods=['POST'])
def verify_2fa():
    pending_id = session.get('pending_2fa_user_id')
    if not pending_id:
        return jsonify({"error": "No pending 2FA verification"}), 400

    from src.database.models import User
    user = User.query.get(pending_id)
    code = request.get_json().get('code', '')

    if not tfa_service.verify_code(user, code):
        return jsonify({"error": "Invalid 2FA code"}), 401

    session.pop('pending_2fa_user_id', None)
    return _finalize_login(user)

def _finalize_login(user):
    from datetime import datetime
    from src.database.models import db
    login_user(user, remember=False)  # Flask-Login secure session cookie
    user.last_login = datetime.utcnow()
    db.session.commit()

    # Also issue a JWT for API/mobile-style access
    access_token = create_access_token(
        identity=str(user.id),
        additional_claims={"role": user.role.value}
    )
    return jsonify({
        "message": "Login successful",
        "access_token": access_token,
        "role": user.role.value
    }), 200

@auth_bp.route('/logout', methods=['POST'])
@login_required
def logout():
    logout_user()
    session.clear()
    return jsonify({"message": "Logged out"}), 200

@auth_bp.route('/setup-2fa', methods=['POST'])
@login_required
def setup_2fa():
    profile = user_service.get_decrypted_profile(current_user)
    result = tfa_service.setup_2fa(current_user, profile['email'])
    return jsonify(result), 200

@auth_bp.route('/confirm-2fa', methods=['POST'])
@login_required
def confirm_2fa():
    code = request.get_json().get('code', '')
    if tfa_service.confirm_and_enable(current_user, code):
        return jsonify({"message": "2FA enabled"}), 200
    return jsonify({"error": "Invalid code"}), 400

@auth_bp.route('/profile', methods=['GET'])
@login_required
def get_profile():
    return jsonify(user_service.get_decrypted_profile(current_user)), 200

@auth_bp.route('/profile', methods=['PUT'])
@login_required
def update_profile():
    data = request.get_json()
    user_service.update_profile(current_user, name=data.get('name'), contact=data.get('contact'))
    return jsonify({"message": "Profile updated"}), 200

# Example admin-only route (RBAC in action)
@auth_bp.route('/admin/users', methods=['GET'])
@roles_required(Role.ADMIN)
def list_all_users():
    from src.database.models import User
    users = User.query.all()
    return jsonify([
        {"id": u.id, "role": u.role.value, "is_banned": u.is_banned} for u in users
    ]), 200

@auth_bp.route('/admin/users/<int:user_id>/ban', methods=['POST'])
@roles_required(Role.ADMIN)
def ban_user(user_id):
    if user_id == current_user.id:
        return jsonify({"error": "Cannot ban yourself"}), 400
    try:
        user = user_service.ban_user(user_id)
        return jsonify({"message": "User banned", "user_id": user.id}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 404

@auth_bp.route('/admin/users/<int:user_id>/unban', methods=['POST'])
@roles_required(Role.ADMIN)
def unban_user(user_id):
    try:
        user = user_service.unban_user(user_id)
        return jsonify({"message": "User unbanned", "user_id": user.id}), 200
    except ValueError as e:
        return jsonify({"error": str(e)}), 404
```

### `app.py` — secure session config (add to Config)
```python
# Add to config.py Config class:
    SESSION_COOKIE_HTTPONLY = True   # JS can't read session cookie
    SESSION_COOKIE_SAMESITE = 'Lax'  # CSRF mitigation
    SESSION_COOKIE_SECURE = True     # HTTPS only (set False for local http testing)
    PERMANENT_SESSION_LIFETIME = 3600
```

```python
# Add to app.py create_app(), after login_manager.init_app(app):
    @login_manager.user_loader
    def load_user(user_id):
        from src.database.models import User
        return User.query.get(int(user_id))
```

### Day 13 Checkpoint
- [ ] Register → Login → 2FA challenge → Success flow works end-to-end
- [ ] Session cookie has HttpOnly + SameSite flags (check browser devtools)
- [ ] Admin-only route returns 403 for regular user, 200 for admin

---

## DAY 14: Resume History Tracking (Option 2)

### `src/database/models.py` (add)
```python
class ResumeVersion(db.Model):
    __tablename__ = 'resume_versions'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, db.ForeignKey('users.id'), nullable=False)
    version_number = Column(Integer, nullable=False)
    file_name = Column(String(255), nullable=False)
    extracted_skills = Column(db.JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    user = db.relationship('User', backref='resume_versions')
```

### `src/services/resume_history_service.py`
```python
from src.database.models import db, ResumeVersion
from sqlalchemy import func

class ResumeHistoryService:
    def save_version(self, user_id: int, file_name: str, skills: list) -> ResumeVersion:
        latest = db.session.query(func.max(ResumeVersion.version_number)) \
            .filter_by(user_id=user_id).scalar() or 0

        version = ResumeVersion(
            user_id=user_id,
            version_number=latest + 1,
            file_name=file_name,
            extracted_skills=skills
        )
        db.session.add(version)
        db.session.commit()
        return version

    def get_history(self, user_id: int) -> list:
        versions = ResumeVersion.query.filter_by(user_id=user_id) \
            .order_by(ResumeVersion.version_number.desc()).all()
        return [{
            "version": v.version_number,
            "file_name": v.file_name,
            "skill_count": len(v.extracted_skills),
            "created_at": v.created_at.isoformat()
        } for v in versions]

    def compare_versions(self, user_id: int, v1: int, v2: int) -> dict:
        version1 = ResumeVersion.query.filter_by(user_id=user_id, version_number=v1).first()
        version2 = ResumeVersion.query.filter_by(user_id=user_id, version_number=v2).first()

        if not version1 or not version2:
            raise ValueError("One or both versions not found")

        skills1, skills2 = set(version1.extracted_skills), set(version2.extracted_skills)
        return {
            "gained_skills": list(skills2 - skills1),
            "lost_skills": list(skills1 - skills2),
            "common_skills": list(skills1 & skills2)
        }
```

### Day 14 Checkpoint
- [ ] Uploading resume twice creates version 1, then version 2
- [ ] History list returns correctly ordered
- [ ] Comparing two versions shows accurate gained/lost skills

---

## DAY 15: Skill Confidence Feedback Loop (Option 3)

### `src/database/models.py` (add)
```python
class SkillFeedback(db.Model):
    __tablename__ = 'skill_feedback'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, db.ForeignKey('users.id'), nullable=False)
    resume_version_id = Column(Integer, db.ForeignKey('resume_versions.id'), nullable=False)
    skill_name = Column(String(100), nullable=False)
    is_correct = Column(Boolean, nullable=False)  # user confirms extraction was right/wrong
    created_at = Column(DateTime, default=datetime.utcnow)
```

### `src/services/feedback_service.py`
```python
from src.database.models import db, SkillFeedback
from sqlalchemy import func

class FeedbackService:
    def record_feedback(self, user_id: int, resume_version_id: int,
                        skill_name: str, is_correct: bool) -> SkillFeedback:
        feedback = SkillFeedback(
            user_id=user_id,
            resume_version_id=resume_version_id,
            skill_name=skill_name,
            is_correct=is_correct
        )
        db.session.add(feedback)
        db.session.commit()
        return feedback

    def get_skill_accuracy_report(self) -> list:
        """
        Aggregate across ALL users: which skills does the extractor
        get wrong most often? Use this to build a correction/synonym list.
        """
        results = db.session.query(
            SkillFeedback.skill_name,
            func.count(SkillFeedback.id).label('total'),
            func.sum(db.case((SkillFeedback.is_correct == False, 1), else_=0)).label('incorrect')
        ).group_by(SkillFeedback.skill_name).all()

        report = []
        for skill, total, incorrect in results:
            accuracy = ((total - incorrect) / total * 100) if total > 0 else 0
            report.append({
                "skill": skill,
                "total_feedback": total,
                "incorrect_count": incorrect,
                "accuracy_pct": round(accuracy, 1)
            })
        return sorted(report, key=lambda x: x['accuracy_pct'])
```

### Day 15 Checkpoint
- [ ] User can mark an extracted skill as correct/incorrect
- [ ] Accuracy report aggregates correctly across feedback entries
- [ ] Low-accuracy skills surface at top of report (candidates for manual correction)

---

## DAY 16: Integration Test — Phase 3 Complete

### `tests/test_phase3_security.py`
```python
"""
Full security + feature integration test.
Run: python tests/test_phase3_security.py
"""
from app import create_app
from src.database.models import db, Role
from src.security.user_service import UserService
from src.security.two_factor import TwoFactorService
from src.services.resume_history_service import ResumeHistoryService
from src.services.feedback_service import FeedbackService

def test_full_phase3():
    app = create_app()
    with app.app_context():
        db.create_all()

        print("="*60)
        print("PHASE 3 SECURITY INTEGRATION TEST")
        print("="*60)

        user_service = UserService()
        tfa_service = TwoFactorService()
        history_service = ResumeHistoryService()
        feedback_service = FeedbackService()

        # 1. Register (encrypted PII + hashed password)
        print("\n[1/6] Registering user...")
        user = user_service.register(
            email="test.phase3@example.com",
            password="SecurePass123!",
            name="Test User",
            contact="+8801000000000"
        )
        print(f"✅ User created, id={user.id}, role={user.role.value}")

        # 2. Verify PII is encrypted in DB (not plaintext)
        assert "test.phase3" not in user.email_encrypted
        print("✅ Email stored encrypted (not plaintext)")

        # 3. Authenticate
        print("\n[2/6] Authenticating...")
        authed = user_service.authenticate("test.phase3@example.com", "SecurePass123!")
        assert authed is not None
        print("✅ Login successful with bcrypt password check")

        wrong = user_service.authenticate("test.phase3@example.com", "wrongpass")
        assert wrong is None
        print("✅ Wrong password correctly rejected")

        # 4. 2FA setup + verify
        print("\n[3/6] Setting up 2FA...")
        setup_result = tfa_service.setup_2fa(user, "test.phase3@example.com")
        import pyotp
        code = pyotp.TOTP(setup_result['secret']).now()
        enabled = tfa_service.confirm_and_enable(user, code)
        assert enabled
        print("✅ 2FA enabled and verified with live TOTP code")

        # 5. Resume history
        print("\n[4/6] Testing resume history...")
        v1 = history_service.save_version(user.id, "resume_v1.pdf", ["Python", "SQL"])
        v2 = history_service.save_version(user.id, "resume_v2.pdf", ["Python", "SQL", "Docker"])
        comparison = history_service.compare_versions(user.id, v1.version_number, v2.version_number)
        assert "Docker" in comparison["gained_skills"]
        print(f"✅ Version comparison works: gained {comparison['gained_skills']}")

        # 6. Feedback loop
        print("\n[5/6] Testing feedback loop...")
        feedback_service.record_feedback(user.id, v2.id, "Docker", True)
        feedback_service.record_feedback(user.id, v2.id, "Python", False)
        report = feedback_service.get_skill_accuracy_report()
        assert len(report) > 0
        print(f"✅ Accuracy report generated: {report}")

        # 7. RBAC check
        print("\n[6/6] Testing RBAC...")
        admin = user_service.register(
            email="admin.phase3@example.com", password="AdminPass123!", role=Role.ADMIN
        )
        assert admin.is_admin()
        assert not user.is_admin()
        print("✅ Role separation confirmed (admin vs regular user)")

        print("\n" + "="*60)
        print("✅ PHASE 3 COMPLETE — ALL SECURITY & FEATURES VERIFIED")
        print("="*60)

if __name__ == "__main__":
    test_full_phase3()
```

---

## Phase 3 Summary

| Day | Component | Security/Feature |
|-----|-----------|---|
| 9 | Flask structure | Config, blueprints |
| 10 | Encryption + Key Mgmt | Fernet + rotation tracking |
| 11 | User model | bcrypt hash, encrypted PII |
| 12 | 2FA | TOTP + QR provisioning |
| 13 | Auth routes | Login/RBAC/secure sessions |
| 14 | Resume history | Version tracking + diffing |
| 15 | Feedback loop | Skill accuracy aggregation |
| 16 | Integration test | End-to-end verification |

**Skipped (documented earlier):** MAC/HMAC verification, dual asymmetric (RSA+ECC), automated key rotation — all replaced by the simpler equivalents above.

---

## Common Issues

**`FERNET_KEY not set`**: Run `python -m src.security.encryption`, paste key into `.env`.

**2FA code always invalid**: Check server/device clock sync — TOTP is time-based.

**`SESSION_COOKIE_SECURE=True` blocks local testing**: Temporarily set `False` for `http://localhost`, `True` in production (https).

---

## Ready for Phase 4?
Phase 4 (Days 17-20) will deploy this — Docker + cloud hosting, now factoring in `.env` secrets management in production.