import os
import re

from werkzeug.utils import secure_filename

from src.limits import MAX_FILE_BYTES, MAX_TEXT_CHARS, MIN_TEXT_CHARS

ALLOWED_EXTENSIONS = {".pdf", ".txt"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ValidationError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def json_object(request):
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValidationError("A JSON object is required.")
    return data


def _clean_text(value, label, max_chars=MAX_TEXT_CHARS):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text.")
    value = value.replace("\x00", "").strip()
    if len(value) > max_chars:
        raise ValidationError(f"{label} is too long (max {max_chars:,} characters).")
    return value


def _short(value, label):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text.")
    value = value.replace("\x00", "").strip()
    if len(value.encode("utf-8")) > 200:
        raise ValidationError(f"{label} is too long.")
    return value


def parse_analysis_request(request):
    form = request.form
    job_text = _clean_text(form.get("job_text"), "Job description")
    if len(job_text) < MIN_TEXT_CHARS:
        raise ValidationError(
            f"Job description is too short (min {MIN_TEXT_CHARS} characters)."
        )

    job_title = (
        _clean_text(form.get("job_title"), "Job title", max_chars=255)
        or "Untitled role"
    )
    company = _clean_text(form.get("company"), "Company", max_chars=255) or None

    resume_text = None
    resume_pdf = None
    file_name = "pasted-resume.txt"
    upload = request.files.get("resume_file")

    if upload is not None and upload.filename:
        extension = os.path.splitext(upload.filename)[1].lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise ValidationError("Only .pdf and .txt files are supported.")
        file_name = (secure_filename(upload.filename) or f"resume{extension}")[:255]

        data = upload.read(MAX_FILE_BYTES + 1)
        if not data:
            raise ValidationError("The uploaded file is empty.")
        if len(data) > MAX_FILE_BYTES:
            raise ValidationError("File too large (max 5 MB).", 413)

        if extension == ".pdf":
            if not data.startswith(b"%PDF-"):
                raise ValidationError("That file doesn't look like a valid PDF.")
            resume_pdf = data
        else:
            resume_text = _clean_text(
                data.decode("utf-8", errors="ignore"),
                "Resume",
            )
    else:
        resume_text = _clean_text(form.get("resume_text"), "Resume")
        if not resume_text:
            raise ValidationError("Upload a resume (PDF or TXT) or paste its text.")

    if resume_text is not None and len(resume_text) < MIN_TEXT_CHARS:
        raise ValidationError(
            f"Resume text is too short (min {MIN_TEXT_CHARS} characters)."
        )

    return {
        "resume_text": resume_text,
        "resume_pdf": resume_pdf,
        "file_name": file_name,
        "job_text": job_text,
        "job_title": job_title,
        "company": company,
    }


def validate_registration(data):
    email = data.get("email")
    password = data.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        raise ValidationError("Email and password are required.")
    email = email.strip()
    if len(email.encode("utf-8")) > 254 or not EMAIL_RE.match(email):
        raise ValidationError("Enter a valid email address.")
    if len(password) < 8:
        raise ValidationError("Password must be at least 8 characters.")
    if len(password.encode("utf-8")) > 72:
        raise ValidationError("Password is too long (max 72 bytes).")
    return {
        "email": email,
        "password": password,
        "name": _short(data.get("name"), "Name"),
        "contact": _short(data.get("contact"), "Contact"),
    }


def validate_profile_update(data):
    return {
        "name": _short(data.get("name"), "Name"),
        "contact": _short(data.get("contact"), "Contact"),
    }


def clean_code(value):
    code = str(value or "").replace(" ", "").strip()
    if not (code.isdigit() and len(code) == 6):
        raise ValidationError("Enter the 6-digit code from your authenticator app.")
    return code
