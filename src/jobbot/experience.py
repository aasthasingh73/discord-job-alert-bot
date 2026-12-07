"""Conservative extraction of published overall experience, never title-level inference."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class ExperienceEvidence:
    minimum: float | None = None
    maximum: float | None = None
    kind: str = 'missing'
    reasons: tuple[str, ...] = ()


_YEARS = re.compile(
    r'(?<![\d.])(?P<low>\d{1,2}(?:\.\d+)?)\s*'
    r'(?:(?:[-–—]|to)\s*(?P<high>\d{1,2}(?:\.\d+)?)\s*)?'
    r'(?:\+|or more|or greater)?\s*(?:years?|yrs?|yoe)\b', re.I)
_HEADINGS = re.compile(
    r'\b(preferred(?: qualifications| requirements)?|nice to have|bonus|'
    r'minimum qualifications|basic qualifications|required qualifications|requirements|qualifications)\s*:', re.I)
_OVERALL = re.compile(r'professional|overall|industry|commercial|work experience|software|backend|back.end|engineering|development|distributed systems', re.I)
_TECH_ONLY = re.compile(r'\b(?:python|java|kotlin|golang|go|c\+\+|javascript|typescript|react|angular|aws|azure|sql|kubernetes|terraform|linux)\b', re.I)
_NON_WORK = re.compile(r'\b(?:degree|bachelor|master|ph\.?d|university|company|founded|anniversary|history|course|study|studies)\b', re.I)


def extract_experience(text: str = '', *, required: str = '', preferred: str = '') -> ExperienceEvidence:
    requirements = []
    preferred_found = False
    invalid = False
    for content, initial_preferred in ((text, False), (required, False), (preferred, True)):
        # Preserve heading scope, including inline headings in HTML-flattened text.
        sections = _HEADINGS.split(content or '')
        preference = initial_preferred
        for index, section in enumerate(sections):
            if index % 2:
                preference = initial_preferred or bool(re.search('preferred|nice to have|bonus', section, re.I))
                continue
            for sentence in re.split(r'[\n;!?]+|(?<!\d)\.(?!\d)', section):
                for match in _YEARS.finditer(sentence):
                    suffix = sentence[match.end():].lower()
                    prefix = sentence[:match.start()].lower()
                    # Classify the local numeric phrase before considering the rest of a sentence.
                    if re.match(r"\s*[- ]?\s*(?:(?:bachelor|master|undergraduate|graduate)[’'s ]*)?(?:degree|course|university|study|studies)\b", suffix):
                        continue
                    if re.search(r'company|founded|anniversary', prefix[-45:]) and re.match(r'\s*(?:ago|old|in business)', suffix):
                        continue
                    if re.match(r'\s*(?:(?:of|in|with)\s+)?(?:experience\s+(?:in|with)\s+)?' + _TECH_ONLY.pattern, suffix, re.I):
                        continue
                    # Numerical references need experience/qualification context, or a bare range.
                    overall = bool(_OVERALL.search(sentence))
                    if _NON_WORK.search(sentence) and not overall:
                        continue
                    if _TECH_ONLY.search(sentence) and not overall:
                        continue
                    meaningful = bool(re.search(r'experience|\bexp\b|required|requires|minimum|at least', sentence, re.I))
                    bare = not (prefix.strip() or suffix.strip())
                    if not (meaningful or overall or bare):
                        continue
                    is_preferred = preference or bool(re.search(r'preferred|preferably|nice.to.have|bonus', sentence, re.I))
                    if is_preferred:
                        preferred_found = True
                        continue
                    low = float(match['low'])
                    high = float(match['high']) if match['high'] else None
                    # "up to 1 year" and "maximum 1 year" publish an upper bound.
                    if high is None and re.search(r'up to|maximum|at most', prefix):
                        low, high = 0.0, low
                    if high is not None and high < low:
                        invalid = True
                        continue
                    requirements.append((low, high))
    unique = set(requirements)
    if invalid or len(unique) > 1:
        return ExperienceEvidence(kind='conflicting', reasons=('Published overall experience requirements are conflicting or ambiguous.',))
    if unique:
        low, high = unique.pop()
        return ExperienceEvidence(low, high, 'explicit_text', ('Published mandatory overall experience requirement.',))
    return ExperienceEvidence(kind='preferred_only' if preferred_found else 'missing', reasons=(
        'Only preferred experience is stated; no hard minimum inferred.' if preferred_found else
        'Published overall experience is unavailable.',))
