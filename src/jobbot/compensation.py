"""Source-published INR annual pay evidence; preferences never exclude unknown pay."""
from dataclasses import replace
from functools import lru_cache
import re

MONEY=re.compile(r'(?<![\w\d.,])(?:(?P<currency>₹|INR|Rs\.?)\s*)?(?P<low>\d{1,3}(?:\.\d+)?)\s*(?:(?:[-–—]|to)\s*(?P<high>\d{1,3}(?:\.\d+)?)\s*)?(?P<plus>\+)?\s*(?P<unit>lpa|lakhs?|lacs?|crores?|cr)\b',re.I)
LABEL=re.compile(r'(?P<fixed>\bfixed(?: compensation| salary| pay)?\b|\bbase (?:salary|compensation|pay)\b)|(?P<total>\bctc\b|\btotal (?:annual )?(?:compensation|pay|package)\b)',re.I)
PAY_SIGNAL=re.compile(r'₹|\b(?:INR|LPA|lakhs?|lacs?|crores?)\b',re.I)
RANK={'International remote USD 100k+':0,'Target fixed compensation':0,'Priority fixed compensation':1,'Consider with published total compensation':2,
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


USD_PAY=re.compile(r'(?:USD\s*|US\$\s*|(?<![A-Z])\$\s*)((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{2,7})(?:\.[0-9]+)?)\s*(k)?(?:\s*(?:[-–—]|to)\s*(?:USD|US\$|\$)?\s*((?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{2,7})(?:\.[0-9]+)?)\s*(k)?)?',re.I)


def assess_usd(job):
    # Geographic salary bands are never silently transferred to an India-based hire.
    if job.annual_usd_min is not None:
        return job
    text='\n'.join([job.salary_text or '',job.description])
    if not re.search(r'USD|US\$|\$',text,re.I):return job
    from .personal_policy import remote_eligibility
    if remote_eligibility(job)[0]!='India eligible':return job
    adjusted=bool(re.search(r'location.adjust|geo(?:graphic)?.{0,15}(?:pay|salary)|compensation.{0,25}(?:location|geography)|salary.{0,25}(?:location|geography)',text,re.I))
    foreign_band=bool(re.search(r'(?:US|USA|United States|UK|United Kingdom|Canada|California|New York).{0,60}(?:salary|pay|compensation|range)|(?:salary|pay|range).{0,60}(?:US.only|US.based|United States)',text,re.I))
    ranges=set()
    for clause in re.split(r'[\n;]',text):
        if re.search(r'(?:US|USA|United States|UK|United Kingdom|Canada|California|New York).{0,60}(?:salary|pay|compensation|range)|(?:salary|pay|range).{0,60}(?:US.only|US.based|United States)',clause,re.I):continue
        india_band=bool(re.search(r'\bIndia\b',clause,re.I))
        if (adjusted or foreign_band) and not india_band:continue
        if re.search(r'(?:expected|expectations|per month|monthly|hourly|per hour)',clause,re.I):continue
        if not re.search(r'annual|annually|per year|/year|yearly|p\.a\.',clause,re.I):continue
        for amount in USD_PAY.finditer(clause):
            low=float(amount[1].replace(',',''))*(1000 if amount[2] else 1)
            high=float(amount[3].replace(',',''))*(1000 if amount[4] else 1) if amount[3] else low
            if amount[4] and not amount[2] and low<1000:low*=1000
            if 10000<=low<=high<=2000000:ranges.add((low,high))
    if len(ranges)!=1:return job
    low,high=next(iter(ranges))
    return replace(job,annual_usd_min=low,annual_usd_max=high,
        compensation_preference='International remote USD 100k+' if low>=100000 else job.compensation_preference,
        compensation_status='Source-published annual USD; not independently verified')


def assess_compensation(job):
    job=assess_usd(job)
    if job.fixed_comp_min_lpa is not None or job.total_comp_min_lpa is not None:
        fixed,high,total,top=job.fixed_comp_min_lpa,job.fixed_comp_max_lpa,job.total_comp_min_lpa,job.total_comp_max_lpa
        proof=job.compensation_evidence;conflict=False
    else:
        if not any(PAY_SIGNAL.search(value or '') for value in (job.salary_text,job.description,job.required_qualifications)):
            return job
        india=bool(re.search(r'\bindia\b|bengaluru|bangalore|hyderabad|pune|mumbai|chennai|gurugram|noida',job.location,re.I))
        fixed,high,total,top,proof,conflict=extract_pay('\n'.join([job.salary_text or '',job.description,job.required_qualifications]),india)
    preference=job.compensation_preference if job.annual_usd_min is not None else 'Unknown / verify compensation'
    if fixed is not None:
        if fixed>=50:preference='Target fixed compensation'
        elif fixed>=40:preference='Priority fixed compensation'
        elif fixed>=35 and total is not None and total>=50:preference='Consider with published total compensation'
        elif fixed<35 or fixed<40 and total is not None and total<50:preference='Below compensation preference'
    status='Conflicting published ranges; verify' if conflict else 'Source-published; not independently verified' if fixed is not None or total is not None else job.compensation_status if job.annual_usd_min is not None else 'Unknown fixed compensation'
    return replace(job,fixed_comp_min_lpa=fixed,fixed_comp_max_lpa=high,total_comp_min_lpa=total,
        total_comp_max_lpa=top,compensation_evidence=proof,compensation_status=status,compensation_preference=preference)


def compensation_text(job):
    def band(low,high):return f'₹{low:g}'+(f'–{high:g}' if high is not None and high!=low else '+' if high is None else '')+'L/year'
    parts=[]
    if job.annual_usd_min is not None:parts.append(f'USD {job.annual_usd_min:,.0f}–{job.annual_usd_max:,.0f}/year')
    if job.fixed_comp_min_lpa is not None:parts.append('Fixed: '+band(job.fixed_comp_min_lpa,job.fixed_comp_max_lpa))
    if job.total_comp_min_lpa is not None:parts.append('Total: '+band(job.total_comp_min_lpa,job.total_comp_max_lpa))
    return ' · '.join([*parts,*(['Salary unverified'] if not parts else []),job.compensation_status,job.compensation_preference])
