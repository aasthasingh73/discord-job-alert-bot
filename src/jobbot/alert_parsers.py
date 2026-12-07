"""Conservative alert-template candidates. Real-template validation is mandatory.

Only labelled job facts and public posting links leave this module. No sender
names, message subjects, whole bodies, attachments or executable content persist.
"""
import base64
from dataclasses import asdict
import hashlib
import json
from email.utils import getaddresses
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .models import Job
from .filters import parse_experience
from .util import clean

DOMAINS = {'naukri':'naukri.com', 'cutshort':'cutshort.io'}
FIELDS = {'company':r'Company|Employer', 'title':r'Job Title|Role|Position',
          'location':r'Location', 'experience':r'Experience|Required Experience',
          'salary':r'Salary|Compensation|CTC'}


def parser_digest():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def load_manifest(path):
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict) or not isinstance(data.get('providers'), dict):
        raise ValueError('Invalid parser manifest')
    if data.get('version') != 1 or data.get('parser_sha256') != parser_digest():
        raise ValueError('Parser manifest does not match this implementation')
    for provider in DOMAINS:
        row = data.get('providers', {}).get(provider, {})
        if not isinstance(row, dict):
            raise ValueError('Invalid provider validation')
        if row.get('sample_origin')=='validated_real_api' and row.get('validation_method')!='authenticated_multipart_agreement':
            raise ValueError('Real API samples require authenticated multipart agreement')
        if (not row.get('validated') or row.get('sample_origin') not in {'sanitized_real','validated_real_api'}
                or set(row.get('formats', [])) != {'html', 'plain'}
                or not row.get('sample_hashes') or not row.get('senders')):
            raise ValueError('Both real provider templates must be validated before activation')
        for sender in row['senders']:
            domain = sender.lower().rsplit('@', 1)[-1]
            if '@' not in sender or not (domain == DOMAINS[provider] or domain.endswith('.'+DOMAINS[provider])):
                raise ValueError('Sender is outside the provider domain')
    return data


def authenticated_sender(headers, provider, allowed):
    values = [h['value'] for h in headers if h.get('name', '').lower() == 'from']
    if len(values) != 1:
        return False
    addresses = getaddresses(values)
    if len(addresses) != 1 or addresses[0][1].lower() not in set(s.lower() for s in allowed):
        return False
    sender_domain = addresses[0][1].rsplit('@', 1)[-1].lower()
    trusted = [h['value'] for h in headers if h.get('name', '').lower() == 'authentication-results'
               and h.get('value', '').lstrip().lower().startswith('mx.google.com;')]
    if len(trusted) != 1:
        return False
    value = re.sub(r'\s+', ' ', trusted[0]).lower()
    dmarc = re.search(r'(?:^|;)\s*dmarc=pass\b([^;]*)', value)
    dkim = re.search(r'(?:^|;)\s*dkim=pass\b([^;]*)', value)
    if not dmarc or not dkim or not re.search(r'header\.from='+re.escape(sender_domain)+r'(?:\s|$)', dmarc[1]):
        return False
    domain = DOMAINS[provider]
    return bool(re.search(r'header\.(?:d|i)=(?:[^\s;]*@)?(?:[a-z0-9-]+\.)*'+re.escape(domain)+r'(?:\s|$)', dkim[1]))


def mime_bodies(payload):
    bodies, parts, total = [], 0, 0
    def visit(part, depth=0):
        nonlocal parts, total
        parts += 1
        if depth > 8 or parts > 40:
            raise ValueError('MIME complexity budget exceeded')
        if part.get('filename') or any(
                h.get('name','').lower() == 'content-disposition'
                and h.get('value','').lower().lstrip().startswith('attachment')
                for h in part.get('headers',[])):
            return
        kind = part.get('mimeType', '').lower()
        body = part.get('body') or {}
        if kind in {'text/plain','text/html'} and body.get('data'):
            raw = base64.urlsafe_b64decode(body['data']+'='*((-len(body['data'])) % 4))
            total += len(raw)
            if total > 256*1024:
                raise ValueError('Alert body budget exceeded')
            bodies.append(('html' if kind == 'text/html' else 'plain', raw.decode('utf-8', errors='replace')))
        if kind.startswith('multipart/'):
            for child in part.get('parts') or []:
                visit(child, depth+1)
    visit(payload)
    return bodies


def posting_link(value, provider):
    try:
        p = urlsplit(value.strip())
        if p.scheme != 'https' or p.username or p.password or p.port not in (None,443):
            return None
        hosts = {DOMAINS[provider], 'www.'+DOMAINS[provider]}
        if p.hostname not in hosts:
            return None
        if provider == 'naukri':
            match = re.fullmatch(r'/job-listings-[A-Za-z0-9_-]+-(\d{8,20})/?', p.path)
            identifier = match[1] if match else None
        else:
            match = re.fullmatch(r'/job/([A-Za-z0-9_-]{3,300})/?', p.path)
            identifier = match[1] if match else None
        if not identifier:
            return None
        return identifier, urlunsplit(('https',p.hostname,p.path.rstrip('/'),'',''))
    except (ValueError, KeyError):
        return None


def facts(text):
    result = {}
    for key, label in FIELDS.items():
        match = re.search(r'(?:^|\n)\s*(?:'+label+r')\s*:\s*([^\n]{1,200})', text, re.I)
        if match:
            value = clean(match[1])
            if not re.search(r'https?://|[\w.+-]+@[\w.-]+\.[a-z]{2,}', value, re.I):
                result[key] = value
    return result


def official_link(links, company, registry):
    for link in links:
        try:
            p = urlsplit(link)
            if p.scheme != 'https' or p.username or p.password or p.port not in (None,443):continue
            parts = p.path.strip('/').split('/')
            if len(parts) < 2:continue
            for source, hosts in [('greenhouse',{'boards.greenhouse.io','job-boards.greenhouse.io',
                    'job-boards.eu.greenhouse.io','boards.eu.greenhouse.io'}),
                    ('ashby',{'jobs.ashbyhq.com'}), ('lever',{'jobs.lever.co'}),
                    ('smartrecruiters',{'jobs.smartrecruiters.com'})]:
                if p.hostname not in hosts:continue
                if source == 'greenhouse' and not (len(parts)==3 and parts[1]=='jobs' and parts[2].isdigit()):continue
                if source in {'ashby','lever'} and not (len(parts)==2 and re.fullmatch(r'[a-fA-F0-9-]{32,36}',parts[1])):continue
                if source == 'smartrecruiters' and not re.match(r'\d{6,}',parts[1]):continue
                if any(c.company_id==company.company_id and b.board_id==parts[0] for c,b in registry.verified_boards(source)):
                    return urlunsplit(('https',p.hostname,p.path,'',''))
        except ValueError:
            continue
    return None


def parse_alert(provider, bodies, registry):
    candidates = []
    for kind, body in bodies:
        if kind == 'plain':
            for block in re.split(r'\n\s*\n', body):
                links = re.findall(r'https://[^\s<>"\x27]+', block)
                candidates.append((block, links))
        else:
            soup = BeautifulSoup(body, 'html.parser')
            for tag in soup(['script','style','iframe','object','form']):tag.decompose()
            for anchor in soup.find_all('a',href=True)[:200]:
                if not posting_link(anchor['href'], provider):continue
                for parent in list(anchor.parents)[:6]:
                    text = parent.get_text('\n',strip=True)
                    if len(text)>6000:break
                    links = [a['href'] for a in parent.find_all('a',href=True)]
                    posting_ids = {p[0] for u in links if (p:=posting_link(u,provider))}
                    data = facts(text)
                    if len(posting_ids)==1 and all(data.get(k) for k in ('company','title','location')):
                        candidates.append((text, links));break
    jobs = {}
    for text, links in candidates[:100]:
        data = facts(text)
        if not all(data.get(k) for k in ('company','title','location')):continue
        company = registry.lookup(data['company'])
        if company is None:continue
        public = next((p for u in links if (p:=posting_link(u,provider))), None)
        if not public:continue
        experience = parse_experience(data.get('experience',''))
        official = official_link(links, company, registry)
        description = 'Required experience: '+data.get('experience','Not published')
        # Alert summaries cannot establish complete remote hiring restrictions.
        uncertain = experience is None or bool(re.search(r'\bremote\b',data['title']+' '+data['location'],re.I))
        job = Job('gmail_'+provider, provider.title()+' email alert', public[0], data['title'],
            company.display_name, data['location'], public[1], company_id=company.company_id,
            description=description, yoe_min=experience[0] if experience else None,
            yoe_max=experience[1] if experience else None,
            salary_text=data.get('salary'), official_application_url=official,
            canonical_posting_url=official, official_application_verified=bool(official),
            delivery_evidence_uncertain=uncertain, posting_date_evidence='Email receipt is not employer publication',
            notification_label='Newly received job alert; employer posting date not published')
        jobs[job.job_id] = job
    return list(jobs.values())
