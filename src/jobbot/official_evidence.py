"""Extract explicit published board ownership evidence, never guess a slug from a name."""
import html
import json
import re
from urllib.parse import urlsplit, parse_qs, unquote


def board_evidence(document, page_url):
    text=html.unescape(document).replace('\\/','/').replace('\\u002F','/').replace('\\u002f','/')
    found={}
    def add(source,identifier,proof,kind='official_link'):
        identifier=identifier.rstrip('.')
        if not re.fullmatch(r'[A-Za-z0-9_.-]+',identifier) or identifier.lower() in {'embed','jobs','users','v1'}:return
        if any(word in identifier.lower() for word in ['nonproduction','demo','sandbox']):return
        found[(source,identifier)]=dict(source=source,board_id=identifier,evidence_page=page_url,evidence=proof,kind=kind)
    for raw in re.findall(r'https?://[^\s<>"\x27\\`]+',text):
        p=urlsplit(raw);parts=p.path.strip('/').split('/');host=p.hostname or ''
        if host=='jobs.ashbyhq.com':add('ashby',parts[0],raw)
        elif host in {'jobs.lever.co','jobs.eu.lever.co'}:add('lever_eu' if '.eu.' in host else 'lever',parts[0],raw)
        elif host=='my.greenhouse.io' and parse_qs(p.query).get('job_board'):
            add('greenhouse',parse_qs(p.query)['job_board'][0],raw,'published_greenhouse_board_reference')
        elif host in {'boards.greenhouse.io','job-boards.greenhouse.io','job-boards.eu.greenhouse.io','boards.eu.greenhouse.io'}:
            source='greenhouse'
            identifier=parse_qs(p.query).get('for',[parts[0]])[0]
            add(source,identifier,raw)
        elif host in {'jobs.smartrecruiters.com','careers.smartrecruiters.com'}:add('smartrecruiters',parts[0],raw)
        elif host in {'boards-api.greenhouse.io','boards-api.eu.greenhouse.io'} and len(parts)>3 and parts[:2]==['v1','boards']:
            add('greenhouse',parts[2],raw)
        elif host=='api.greenhouse.io' and len(parts)>3 and parts[:2]==['v1','boards']:
            add('greenhouse',parts[2],raw,'published_public_api_reference')
        elif host=='api.lever.co' and len(parts)>2 and parts[:2]==['v0','postings']:
            add('lever',parts[2],raw,'published_public_api_reference')
        elif host=='api.ashbyhq.com' and len(parts)>2 and parts[:2]==['posting-api','job-board']:
            add('ashby',parts[2],raw,'published_public_api_reference')
    if 'smart_widget.js' in text:
        for value in re.findall(r'["\x27]?company_code["\x27]?\s*:\s*["\x27]([A-Za-z0-9_.-]+)',text):
            add('smartrecruiters',value,'Published SmartRecruiters widget company_code='+value,'published_widget_configuration')
    if 'boards-api.greenhouse.io' in text:
        for value in re.findall(r'(?:["\x27]?(?:boardToken|boardId|company)["\x27]?)\s*[:=]\s*["\x27]([A-Za-z0-9_.-]+)["\x27]',text):
            add('greenhouse',value,'Published Greenhouse public board configuration='+value,'published_widget_configuration')
    for value in re.findall(r'["\x27][A-Z_]*PUBLIC_GREENHOUSE_BOARD_ID["\x27]\s*:\s*["\x27]([A-Za-z0-9_.-]+)',text):
        add('greenhouse',value,'Published PUBLIC_GREENHOUSE_BOARD_ID='+value,'published_widget_configuration')
    # Webflow code islands encode JSON props in HTML attributes (6sense OpenRoles).
    from bs4 import BeautifulSoup
    for island in BeautifulSoup(document, 'html.parser').find_all('code-island', attrs={'data-props': True}):
        try:
            props = json.loads(island['data-props'])
        except (ValueError, TypeError):
            continue
        if isinstance(props, dict) and 'greenhouse' in str(props.get('errorText', '')).lower():
            value = props.get('board')
            if isinstance(value, str):
                add('greenhouse', value, 'Published Greenhouse OpenRoles widget board='+value,
                    'published_widget_configuration')
    return list(found.values())
