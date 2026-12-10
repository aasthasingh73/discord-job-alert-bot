from dataclasses import replace
from datetime import timedelta

import pytest

from conftest import make_job, run
from jobbot.experience import extract_experience
from jobbot.filters import build_query, parse_experience
from jobbot.models import JobLocation, MatchClassification as M, TargetRegion as R
from jobbot.personal_policy import evaluate_job, ranking_key
from jobbot.util import utcnow


def assess(title='Software Engineer II', description='3–5 years of professional software engineering experience.', **kwargs):
    return evaluate_job(make_job(title=title, company='Amazon', location=kwargs.pop('location','Bengaluru, India'),
                                 description=description, **kwargs))


@pytest.mark.parametrize('title',[
    'Software Engineer','Software Engineer II','Software Developer','Software Development Engineer',
    'SDE','SDE-II','SWE II','SWE III','Backend Engineer','Backend Software Engineer',
    'Python Backend Engineer','Java Backend Engineer','Platform Engineer','Infrastructure Software Engineer',
    'Distributed Systems Engineer','Systems Software Engineer','Member of Technical Staff','MTS',
    'Senior Member of Technical Staff','Senior Software Engineer','sr. software engineer',
])
def test_supported_roles(title):
    job=assess(title,description='Design backend services and distributed systems. 3–5 years of software engineering experience.')
    assert job.match_classification == M.HIGH_MATCH
    assert job.published_experience_min == 3 and job.published_experience_max == 5


@pytest.mark.parametrize('title',[
    'Software Engineering Intern','Software Engineer Internship','New Graduate Software Engineer',
    'Graduate Software Engineer','Graduate Program','Fresher Software Developer','Apprentice Engineer',
    'Engineering Manager','Director of Software Engineering','Principal Engineer','Staff Software Engineer',
    'Senior Staff Engineer','Distinguished Engineer','Solutions Architect','SDET','QA Engineer',
    'Test Automation Engineer','Technical Support Engineer','Customer Support Engineer','Solutions Consultant',
    'Sales Engineer','Business Analyst','Data Analyst','Data Engineer','Research Scientist',
    'Frontend Engineer','Mobile Engineer','iOS Engineer','Android Software Engineer',
])
def test_excluded_roles(title):
    assert assess(title).match_classification == M.REJECTED


@pytest.mark.parametrize('title,description,classification',[
    ('Full Stack Engineer','Build backend APIs and distributed systems. 3–5 years experience.',M.HIGH_MATCH),
    ('Full Stack Engineer','3–5 years experience. Work on features.',M.REJECTED),
    ('Platform Engineer','3–5 years experience. Perform manual deployments and server administration.',M.REJECTED),
    ('Platform Engineer','',M.NEEDS_REVIEW),
    ('Software Engineer','Primary focus is exclusively frontend development. 3–5 years experience.',M.REJECTED),
    ('Technical Lead Software Engineer','Manage a team of engineers. 3–5 years experience.',M.REJECTED),
    ('Lead Software Engineer','Build backend APIs. 3–5 years experience.',M.NEEDS_REVIEW),
    ('Member of Technical Staff','3–5 years experience.',M.HIGH_MATCH),
    ('Software Engineer','',M.NEEDS_REVIEW),
])
def test_actual_responsibilities(title,description,classification):
    assert assess(title,description).match_classification == classification


@pytest.mark.parametrize('text,low,high',[
    ('3+ years of professional experience',3,None),('3–5 years of software engineering experience',3,5),
    ('3 to 5 years of professional experience',3,5),('At least 4 years of experience',4,None),
    ('Minimum 2 years of experience',2,None),('2 years of professional software engineering experience',2,None),
    ('5 or more years of software development experience',5,None),
    ('5 years or more of experience',5,None),('Maximum 1 year of experience',0,1),
])
def test_explicit_experience_formats(text,low,high):
    e=extract_experience(text)
    assert (e.minimum,e.maximum,e.kind) == (low,high,'explicit_text')


@pytest.mark.parametrize('minimum,classification',[(2,M.GOOD_MATCH),(3,M.HIGH_MATCH),(4,M.HIGH_MATCH),
    (5,M.STRETCH_MATCH),(6,M.STRETCH_MATCH),(7,M.REJECTED),(10,M.REJECTED)])
def test_experience_boundaries(minimum,classification):
    assert assess(description=f'{minimum}+ years of professional experience.').match_classification == classification


@pytest.mark.parametrize('text',[
    'Company founded 20 years ago.', 'Four-year degree. 2 years studying at university.',
    '3 years of Python experience.', '5 years working with Java.', 'Minimum 4 years of AWS experience.',
    '100 employees, 40 countries and 5 offices.',
])
def test_irrelevant_numbers_are_not_overall_experience(text):
    job=assess(description=text)
    assert job.published_experience_min is None and job.published_experience_max is None
    assert job.match_classification == M.NEEDS_REVIEW


def test_preferred_and_conflicting_experience():
    job=assess(description='Minimum qualifications: 3 years of software engineering experience. Preferred qualifications: 8 years of software experience.')
    assert job.match_classification == M.HIGH_MATCH and job.published_experience_min == 3
    only=assess(description='Preferred: 8 years of professional experience.')
    assert only.match_classification == M.NEEDS_REVIEW
    conflict=assess(description='3–5 years of professional experience. 5–6 years of professional experience.')
    assert conflict.match_classification == M.NEEDS_REVIEW and conflict.experience_evidence_type == 'conflicting'
    assert assess(description='0–1 years of professional experience.').match_classification == M.REJECTED


def test_no_title_fabrication():
    for title in ['Software Engineer II','SWE III','Senior Software Engineer','Senior Member of Technical Staff']:
        result=assess(title,description='')
        assert result.published_experience_min is None and result.published_experience_max is None
        assert result.match_classification == M.NEEDS_REVIEW


@pytest.mark.parametrize('location',[
    'Bengaluru','Bangalore','BLR','Hyderabad','Pune','Gurgaon','Gurugram','Noida','Delhi NCR',
    'Mumbai','Chennai','Kochi, India','Ahmedabad','Indore','Lucknow','India','Jaipur, Rajasthan',
    'Bengaluru, India; London, UK',
])
def test_indian_locations(location):
    assert R.INDIA in assess(location=location).target_regions


@pytest.mark.parametrize('location',[
    'London, Ontario, Canada','Dublin, Ohio, US','Hyderabad, Pakistan','Delhi, Ontario, Canada',
    'Mumbai, US','London','Dublin','Manchester, UK','Cork, Ireland','Unknown',
])
def test_ambiguous_or_foreign_locations(location):
    assert assess(location=location).match_classification == M.REJECTED


@pytest.mark.parametrize('location', ['London, UK','London, United Kingdom','Greater London, England','Dublin, Ireland','Dublin, IE'])
def test_london_dublin(location):
    job=assess(location=location)
    assert job.target_regions == (R.LONDON_DUBLIN,)
    assert job.sponsorship_status == 'Unverified'


def test_structured_locations_and_sponsorship():
    job=assess(location='',structured_locations=(JobLocation('London','GB'),JobLocation('Bengaluru','IN')),
               description='3–5 years experience. Visa sponsorship is available.')
    assert set(job.target_regions)=={R.INDIA,R.LONDON_DUBLIN}
    assert job.sponsorship_status == 'Sponsorship explicitly available'
    job=assess(location='Dublin, Ireland',description='3–5 years experience. No visa sponsorship. Existing work authorization is required.')
    assert job.sponsorship_status == 'Sponsorship explicitly unavailable'
    assert job.work_authorization_requirement == 'Existing work authorization required'


@pytest.mark.parametrize('location,kwargs,expected',[
    ('Remote — India',{},True), ('Remote',{'eligible_countries':('IN','GB')},True),
    ('Worldwide',{},True),('Anywhere in the World',{},True),
    ('Remote',{'worldwide_eligible':True},True),('Remote',{},False),('',{},False),
    ('Work from home',{},False),('APAC',{},False),('Asia',{},False),('EMEA',{},False),
    ('US remote',{},False),('Europe-only',{},False),('Worldwide',{'excluded_countries':('India',)},False),
    ('Worldwide except India',{},False),('APAC',{'eligible_countries':('India',)},True),
    ('US-only',{'eligible_countries':('IN',)},False),
    ('Remote',{'description':'3–5 years experience. Our global team spans Asia.'},False),
    ('Remote',{'description':'3–5 years experience. Candidates based in India are eligible.'},True),
    ('Worldwide',{'description':'3–5 years experience. Candidates must be based in the US.'},False),
    ('Remote India',{'work_mode':'hybrid'},False),
])
def test_remote_india(location,kwargs,expected):
    job=assess(location=location,remote=True,**kwargs)
    assert (R.REMOTE_INDIA in job.target_regions) is expected
    if not expected and job.work_mode != 'hybrid':
        assert job.match_classification == M.REJECTED


def test_narrow_queries_never_override_policy():
    query=build_query('principal engineer',0,50,'India or remote','any')
    job=evaluate_job(make_job(company='Amazon',title='Principal Engineer',location='India'),query)
    assert job.match_classification == M.REJECTED
    job=make_job(company='Amazon',title='Senior Software Engineer',location='India',yoe_min=8)
    assert evaluate_job(job,build_query('software engineer',0,50,'India','any')).match_classification == M.REJECTED


def test_deterministic_ranking():
    a=assess(location='Bangalore, India',posted_at=utcnow(),company_priority_category='Tier 1')
    b=replace(a,job_id='2',location='Pune, India',posted_at=a.posted_at+timedelta(hours=1))
    assert sorted([b,a],key=ranking_key)==[a,b]
    missing=assess(description='',location='Bangalore, India',company_priority_category='Tier 1')
    stretch=assess(description='6+ years of professional experience.',location='Pune, India')
    assert ranking_key(stretch)<ranking_key(missing)
    assert sorted([b,a],key=ranking_key)==sorted([a,b],key=ranking_key)


@pytest.mark.parametrize('text',[
    "A 4 year degree and 3 years of professional software engineering experience.",
    "Company founded 20 years ago and requires 3 years of professional experience.",
    "3 years of Python experience and 4 years of professional software engineering experience.",
])
def test_local_number_context(text):
    e=extract_experience(text)
    assert e.kind=='explicit_text'
    assert e.minimum==(4 if text.startswith('3 years of Python') else 3)


def test_independent_london_remote_region_is_not_india_eligibility():
    job=assess(location='London, UK',remote=True)
    assert job.target_regions==(R.LONDON_DUBLIN,)
    assert job.remote_eligibility_status=='India excluded'
    assert job.match_classification==M.HIGH_MATCH
    india=build_query('software engineer',0,50,'India','remote')
    assert evaluate_job(job,india).match_classification==M.REJECTED
    london=build_query('software engineer',0,50,'London','remote')
    assert evaluate_job(job,london).match_classification==M.HIGH_MATCH


def test_remote_structured_indian_job_location():
    job=assess(location='',remote=True,structured_locations=(JobLocation('Remote','IN'),))
    assert job.target_regions==(R.REMOTE_INDIA,)


@pytest.mark.parametrize('text',[
    'We are unable to provide visa sponsorship.',
    "We can't offer sponsorship.",
    'We do not provide sponsorship.',
])
def test_negated_sponsorship_is_never_available(text):
    result=assess(location='London, UK',description='3–5 years experience. '+text)
    assert result.sponsorship_status=='Sponsorship explicitly unavailable'


@pytest.mark.parametrize('location',['Delhi, NY','Mumbai, Japan','Hyderabad, Sindh','Bangalore, Australia'])
def test_foreign_or_unresolved_suffix_cannot_inherit_india(location):
    assert assess(location=location).match_classification==M.REJECTED


def test_multiple_comma_separated_country_locations():
    assert set(assess(location='Bangalore, India, London, UK').target_regions)=={R.INDIA,R.LONDON_DUBLIN}


def test_structured_country_conflicts_and_hybrid_override():
    assert assess(location='',structured_locations=(JobLocation('London, UK','US'),)).match_classification==M.REJECTED
    job=assess(location='Remote India',remote=True,structured_locations=(JobLocation('India','IN','hybrid'),))
    assert R.REMOTE_INDIA not in job.target_regions and R.INDIA in job.target_regions
