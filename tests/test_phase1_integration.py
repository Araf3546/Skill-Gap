import os
from pathlib import Path

import pytest

from src.extraction.skill_extractor import SkillExtractorPipeline
from src.preprocessing.text_cleaner import TextPreprocessor


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_SLOW") != "1",
    reason="Loads the spaCy skill model; run with RUN_SLOW=1.",
)


def test_resume_text_preprocessing_and_skill_extraction():
    project_root = Path(__file__).resolve().parents[1]
    resume_path = project_root / "data" / "raw" / "sample_resume_1.txt"
    resume_text = resume_path.read_text(encoding="utf-8")

    preprocessor = TextPreprocessor()
    cleaned_text = " ".join(preprocessor.preprocess(resume_text))
    result = SkillExtractorPipeline().extract_skills(resume_text)

    assert cleaned_text
    assert result["skills"]
