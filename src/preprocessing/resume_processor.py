import os

import pdfplumber

from src.extraction.skill_extractor import SkillExtractorPipeline
from src.preprocessing.text_cleaner import TextPreprocessor

MAX_PDF_PAGES = 15


class ResumeProcessor:
    def __init__(self, skill_extractor=None):
        self.skill_extractor = skill_extractor or SkillExtractorPipeline()
        self.preprocessor = TextPreprocessor()
    
    def extract_text_from_pdf(self, source) -> str:
        """Extract text from a path or a seekable file-like object."""
        parts = []
        try:
            with pdfplumber.open(source) as pdf:
                for page in pdf.pages[:MAX_PDF_PAGES]:
                    parts.append(page.extract_text() or "")
        except Exception as e:
            raise ValueError(f"PDF extraction failed: {e}")
        return "\n".join(parts)

    def process_text(self, raw_text: str) -> dict:
        skills_result = self.skill_extractor.extract_skills(raw_text)
        skills = [skill['skill'] for skill in skills_result['skills']]
        return {
            "raw_text": raw_text,
            "skills": skills,
            "skill_count": len(skills),
            "text_length": len(raw_text),
        }
    
    def process_resume(self, file_path: str) -> dict:
        """
        Complete resume processing:
        PDF/Text → Clean text → Extract skills
        """
        # Extract text
        if file_path.lower().endswith('.pdf'):
            raw_text = self.extract_text_from_pdf(file_path)
        else:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
                raw_text = f.read()
        return self.process_text(raw_text)

# Test
if __name__ == "__main__":
    processor = ResumeProcessor()
    result = processor.process_resume("data/raw/sample_resume_1.txt")
    print(f"Skills extracted: {result['skills'][:5]}...")