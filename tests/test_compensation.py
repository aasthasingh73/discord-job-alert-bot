import pytest
from conftest import make_job
from jobbot.compensation import assess_compensation,compensation_text
from jobbot.personal_policy import evaluate_job,ranking_key

@pytest.mark.parametrize('text,fixed,total,preference',[
 ('Fixed: ₹50–60 LPA',50,None,'Target fixed compensation'),
 ('Base salary INR 40 LPA',40,None,'Priority fixed compensation'),
 ('Fixed: INR 35–39 LPA; CTC: INR 50–60 LPA',35,50,'Consider with published total compensation'),
 ('INR 38 LPA fixed; INR 60 LPA total compensation',38,60,'Consider with published total compensation'),
 ('Fixed ₹32 LPA',32,None,'Below compensation preference'),
 ('Fixed: ₹35 LPA; CTC: ₹45 LPA',35,45,'Below compensation preference'),
 ('CTC: ₹60 LPA',None,60,'Unknown / verify compensation'),
 ('Salary: INR 50 LPA',None,None,'Unknown / verify compensation'),
 ('Salary not disclosed',None,None,'Unknown / verify compensation'),
 ('Fixed: USD 60 LPA',None,None,'Unknown / verify compensation'),
 ('Expected salary: ₹60 LPA fixed',None,None,'Unknown / verify compensation'),
 ('Fixed: ₹5 lakh per month',None,None,'Unknown / verify compensation'),
 ('Annual base salary: INR 1 crore',100,None,'Target fixed compensation'),
 ('Fixed ₹50+ LPA',50,None,'Target fixed compensation'),
])
def test_explicit_annual_inr_evidence_and_preferences(text,fixed,total,preference):
 j=assess_compensation(make_job(description=text))
 assert j.fixed_comp_min_lpa==fixed and j.total_comp_min_lpa==total
 assert j.compensation_preference==preference
 assert 'independently verified' in j.compensation_status if fixed is not None or total is not None else 'Unknown' in j.compensation_status


def test_exact_value_is_not_invented_as_open_ended():
 j=assess_compensation(make_job(description='Fixed ₹50 LPA'))
 assert j.fixed_comp_max_lpa==50 and '₹50L/year' in compensation_text(j) and '50+' not in compensation_text(j)


def test_unknown_and_lower_pay_do_not_override_technical_match():
 for pay in ('','Salary: undisclosed','Fixed ₹25 LPA'):
  j=evaluate_job(make_job(title='Software Engineer II',description='Build backend APIs. Required 3-5 years of professional software engineering experience.\n'+pay))
  assert j.match_classification.value!='REJECTED'


def test_fixed_compensation_priority_survives_compact_history():
 from jobbot.job_history import compact_job,restore_job
 a=evaluate_job(make_job(description='Required 3-5 years of professional software engineering experience.\nFixed: INR 50 LPA'))
 b=evaluate_job(make_job(description='Required 3-5 years of professional software engineering experience.'))
 assert ranking_key(a)<ranking_key(b)
 restored=evaluate_job(restore_job(compact_job(a)))
 assert restored.fixed_comp_min_lpa==50 and restored.compensation_preference==a.compensation_preference
