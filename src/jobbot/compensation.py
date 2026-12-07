"""Source-published INR annual pay evidence; preferences never exclude unknown pay."""
from dataclasses import replace
from functools import lru_cache
import re

MONEY=re.compile(r'(?<![\w\d.,])(?:(?P<currency>₹|INR|Rs\.?)\s*)?(?P<low>\d{1,3}(?:\.\d+)?)\s*(?:(?:[-–—]|to)\s*(?P<high>\d{1,3}(?:\.\d+)?)\s*)?(?P<plus>\+)?\s*(?P<unit>lpa|lakhs?|lacs?|crores?|cr)\b',re.I)
LABEL=re.compile(r'(?P<fixed>\bfixed(?: compensation| salary| pay)?\b|\bbase (?:salary|compensation|pay)\b)|(?P<total>\bctc\b|\btotal (?:annual )?(?:compensation|pay|package)\b)',re.I)
PAY_SIGNAL=re.compile(r'₹|\b(?:INR|LPA|lakhs?|lacs?|crores?)\b',re.I)
RANK={'Target fixed compensation':0,'Priority fixed compensation':1,'Consider with published total compensation':2,
      'Unknown / verify compensation':3,'Below compensation preference':4}


@lru_cache(maxsize=512)
def extract_pay(text,india):
    fixed=set();total=set();evidence=[]
    for clause in re.split(r'[\n;]',text[:90000]):
        if re.search(r'expected salary|salary expectations|candidate expectations|\b(?:USD|EUR|GBP|AUD|CAD)\b|[$€£]',clause,re.I):continue
        amounts=list(MONEY.finditer(clause));labels=list(LABEL.finditer(clause))
        for index,amount in enumerate(amounts):
            unit=amount['unit'].lower()
            if not amount['currency'] and not india:continue
            if unit!='lpa' and not re.search(r'per (?:annum|year)|annual|yearly|p\.a\.',clause,re.I):continue
            if re.search(r'per month|monthly',clause,re.I):continue
            lo=float(amount['low']);hi=float(amount['high']) if amount['high'] else None if amount['plus'] else lo
            factor=100 if unit.startswith(('cr','crore')) else 1
            lo*=factor;hi=hi*factor if hi is not None else None
            if lo<=0 or hi is not None and hi<lo:continue
            left=amounts[index-1].end() if index else 0
            right=amounts[index+1].start() if index+1<len(amounts) else len(clause)
            candidates=[]
            for label in labels:
                if left<=label.start() and label.end()<=right:
                    distance=amount.start()-label.end() if label.end()<=amount.start() else label.start()-amount.end()
                    if 0<=distance<=60:candidates.append((distance,0 if label.end()<=amount.start() else 1,label))
            if not candidates:continue
            label=min(candidates,key=lambda x:(x[0],x[1]))[-1]
            (fixed if label['fixed'] else total).add((lo,hi))
            evidence.append(('Fixed' if label['fixed'] else 'Total')+': '+amount.group().strip())
    # Multiple distinct ranges are not fabricated into a single verified offer.
    f=next(iter(fixed)) if len(fixed)==1 else (None,None)
    t=next(iter(total)) if len(total)==1 else (None,None)
    return (*f,*t,'; '.join(dict.fromkeys(evidence))[:220],len(fixed)>1 or len(total)>1)


def assess_compensation(job):
    if job.fixed_comp_min_lpa is not None or job.total_comp_min_lpa is not None:
        fixed,high,total,top=job.fixed_comp_min_lpa,job.fixed_comp_max_lpa,job.total_comp_min_lpa,job.total_comp_max_lpa
        proof=job.compensation_evidence;conflict=False
    else:
        if not any(PAY_SIGNAL.search(value or '') for value in (job.salary_text,job.description,job.required_qualifications)):
            return job
        india=bool(re.search(r'\bindia\b|bengaluru|bangalore|hyderabad|pune|mumbai|chennai|gurugram|noida',job.location,re.I))
        fixed,high,total,top,proof,conflict=extract_pay('\n'.join([job.salary_text or '',job.description,job.required_qualifications]),india)
    preference='Unknown / verify compensation'
    if fixed is not None:
        if fixed>=50:preference='Target fixed compensation'
        elif fixed>=40:preference='Priority fixed compensation'
        elif fixed>=35 and total is not None and total>=50:preference='Consider with published total compensation'
        elif fixed<35 or fixed<40 and total is not None and total<50:preference='Below compensation preference'
    status='Conflicting published ranges; verify' if conflict else 'Source-published; not independently verified' if fixed is not None or total is not None else 'Unknown fixed compensation'
    return replace(job,fixed_comp_min_lpa=fixed,fixed_comp_max_lpa=high,total_comp_min_lpa=total,
        total_comp_max_lpa=top,compensation_evidence=proof,compensation_status=status,compensation_preference=preference)


def compensation_text(job):
    def band(low,high):return f'₹{low:g}'+(f'–{high:g}' if high is not None and high!=low else '+' if high is None else '')+'L/year'
    parts=[]
    if job.fixed_comp_min_lpa is not None:parts.append('Fixed: '+band(job.fixed_comp_min_lpa,job.fixed_comp_max_lpa))
    if job.total_comp_min_lpa is not None:parts.append('Total: '+band(job.total_comp_min_lpa,job.total_comp_max_lpa))
    return ' · '.join([*parts,job.compensation_status,job.compensation_preference])
