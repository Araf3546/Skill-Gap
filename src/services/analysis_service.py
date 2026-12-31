"""Run the resume/job pipeline and persist user-owned analysis results."""
import io
import re

from sqlalchemy.orm import joinedload

from src.database.models import (
    Analysis,
    JobDescription,
    Resume,
    ResumeVersion,
    SkillGap,
    db,
)
from src.limits import MIN_TEXT_CHARS
from src.services import pipeline
from src.services.feedback_services import FeedbackService
from src.services.resume_history_service import ResumeHistoryService

PRIORITY_RANK = {"CRITICAL": 0, "IMPORTANT": 1, "NICE_TO_HAVE": 2}
_OPTIONAL_HEADER = re.compile(
    r"^\W*(preferred|nice[\s-]to[\s-]have|bonus|desirable|good[\s-]to[\s-]have)"
    r"\b[^\n]{0,50}$",
    re.IGNORECASE | re.MULTILINE,
)


class AnalysisError(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.message = message
        self.status = status


def _iso_utc(value):
    return value.isoformat() + "Z"


def _dedupe(skills):
    seen = set()
    unique = []
    for skill in skills:
        cleaned = skill.strip()
        folded = cleaned.casefold()
        if cleaned and folded not in seen:
            seen.add(folded)
            unique.append(cleaned)
    return unique


def _skill_pattern(skill):
    return re.compile(
        r"(?<![A-Za-z0-9])" + re.escape(skill) + r"(?![A-Za-z0-9])",
        re.IGNORECASE,
    )


def job_skill_frequency(job_text, skills):
    optional_header = _OPTIONAL_HEADER.search(job_text)
    optional_start = optional_header.start() if optional_header else len(job_text)
    frequency = {}
    for skill in skills:
        positions = [match.start() for match in _skill_pattern(skill).finditer(job_text)]
        count = max(len(positions), 1)
        if positions and positions[0] < optional_start:
            count += 2
        frequency[skill] = count
    return frequency


def _parse_hours(value):
    match = re.match(r"\s*(\d+)", value or "")
    return int(match.group(1)) if match else 0


def run_analysis(
    user_id,
    resume_text=None,
    resume_pdf=None,
    file_name="resume",
    job_text="",
    job_title="Untitled role",
    company=None,
):
    resume_processor = pipeline.get_resume_processor()
    job_processor = pipeline.get_job_processor()
    orchestrator = pipeline.get_orchestrator()

    if resume_pdf is not None:
        try:
            resume_text = resume_processor.extract_text_from_pdf(io.BytesIO(resume_pdf))
        except ValueError as error:
            raise AnalysisError(
                "We couldn't read that PDF. It may be corrupted or password-protected."
            ) from error

    resume_text = (resume_text or "").replace("\x00", "").strip()
    job_text = (job_text or "").replace("\x00", "").strip()
    if len(resume_text) < MIN_TEXT_CHARS:
        raise AnalysisError(
            "No readable text found in the resume. Scanned or image-only PDFs aren't "
            "supported: upload a text-based PDF or paste the text."
        )
    if len(job_text) < MIN_TEXT_CHARS:
        raise AnalysisError("Job description is too short.")

    with pipeline.ml_lock:
        resume_skills = _dedupe(resume_processor.process_text(resume_text)["skills"])
        job_skills = _dedupe(job_processor.process_job_description(job_text)["skills"])

    if not resume_skills:
        raise AnalysisError("No skills were detected in the resume.")
    if not job_skills:
        raise AnalysisError("No skills were detected in the job description.")

    frequency = job_skill_frequency(job_text, job_skills)
    with pipeline.ml_lock:
        result = orchestrator.run(
            resume_skills,
            job_skills,
            job_skill_freq=frequency,
        )

    report = result["report"]
    path_by_skill = {
        entry["skill"]: entry
        for entry in result["learning_path"]["learning_path"]
    }

    try:
        version, _ = ResumeHistoryService().save_version_if_changed(
            user_id,
            file_name,
            resume_skills,
            commit=False,
        )
        resume = Resume(
            user_id=user_id,
            resume_version_id=version.id,
            file_name=file_name,
            raw_text=None,
            file_path=None,
            extracted_skills=resume_skills,
        )
        job = JobDescription(
            title=job_title,
            company=company,
            description_text=job_text,
            extracted_skills=job_skills,
        )
        db.session.add_all([resume, job])
        db.session.flush()

        analysis = Analysis(
            resume_id=resume.id,
            job_description_id=job.id,
            match_score=report["summary"]["overall_match"],
            matched_skills=report["matched_skills"],
            missing_skills=report["learning_priority_order"],
        )
        db.session.add(analysis)
        db.session.flush()

        for gap in report["skill_gaps"]:
            learning_entry = path_by_skill.get(gap["skill"])
            db.session.add(SkillGap(
                analysis_id=analysis.id,
                skill_name=gap["skill"][:255],
                priority=gap["priority"],
                recommended_courses=(
                    learning_entry["courses"] if learning_entry else []
                ),
                estimated_learning_time=(
                    f"{learning_entry['estimated_hours']} hours"
                    if learning_entry else None
                ),
            ))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return analysis, result["from_cache"]


def serialize_analysis(analysis):
    gaps = sorted(
        analysis.skill_gaps,
        key=lambda gap: (
            PRIORITY_RANK.get(gap.priority, 9),
            gap.skill_name.casefold(),
        ),
    )
    resume = analysis.resume
    job = analysis.job_description
    feedback = {}
    if resume.resume_version_id:
        feedback = FeedbackService().get_user_feedback(
            resume.user_id,
            resume.resume_version_id,
        )

    return {
        "id": analysis.id,
        "created_at": _iso_utc(analysis.created_at),
        "match_score": round(analysis.match_score or 0, 1),
        "job": {"title": job.title, "company": job.company},
        "job_skills": job.extracted_skills or [],
        "resume": {
            "file_name": resume.file_name,
            "version_id": resume.resume_version_id,
            "version_number": (
                resume.version.version_number if resume.version else None
            ),
            "skills": resume.extracted_skills or [],
        },
        "matched_skills": analysis.matched_skills or [],
        "skill_gaps": [{
            "skill": gap.skill_name,
            "priority": gap.priority,
            "courses": gap.recommended_courses or [],
            "estimated_learning_time": gap.estimated_learning_time,
        } for gap in gaps],
        "estimated_total_hours": sum(
            _parse_hours(gap.estimated_learning_time) for gap in gaps
        ),
        "feedback": feedback,
    }


def list_analyses(user_id, limit=50):
    rows = (
        Analysis.query
        .join(Resume, Analysis.resume_id == Resume.id)
        .filter(Resume.user_id == user_id)
        .options(joinedload(Analysis.job_description))
        .order_by(Analysis.created_at.desc(), Analysis.id.desc())
        .limit(limit)
        .all()
    )
    return [{
        "id": analysis.id,
        "created_at": _iso_utc(analysis.created_at),
        "match_score": round(analysis.match_score or 0, 1),
        "job_title": analysis.job_description.title,
        "company": analysis.job_description.company,
        "gap_count": len(analysis.missing_skills or []),
    } for analysis in rows]


def get_owned_analysis(analysis_id, user_id):
    return (
        Analysis.query
        .join(Resume, Analysis.resume_id == Resume.id)
        .filter(Analysis.id == analysis_id, Resume.user_id == user_id)
        .first()
    )


def save_skill_feedback(user_id, version_id, skill, is_correct):
    version = ResumeVersion.query.filter_by(
        id=version_id,
        user_id=user_id,
    ).first()
    if version is None:
        raise AnalysisError("Resume version not found.", 404)
    canonical_skill = next(
        (
            existing for existing in version.extracted_skills
            if existing.casefold() == skill.strip().casefold()
        ),
        None,
    )
    if canonical_skill is None:
        raise AnalysisError("That skill isn't part of this resume version.", 400)
    FeedbackService().upsert_feedback(
        user_id,
        version_id,
        canonical_skill,
        is_correct,
    )
