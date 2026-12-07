import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jobbot.gmail_auth import TokenProvider
from jobbot.alert_parsers import load_manifest
from test_gmail_alerts import config,headers,payload


def setup_module_import(monkeypatch):
    monkeypatch.syspath_prepend(str(Path('scripts').resolve()))
    spec=importlib.util.spec_from_file_location('setup_jobbot_gmail','scripts/setup_gmail.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_shared_setup_validates_real_mime_agreement_without_retaining_mail(monkeypatch,tmp_path,capsys):
    module=setup_module_import(monkeypatch)
    async def token(*args,**kwargs):return 'synthetic-private-token'
    monkeypatch.setattr(TokenProvider,'token',token)
    responses={'profile':{'emailAddress':config().account},'labels':{'labels':[
        {'id':'Label_naukri','name':'JobAlerts/Naukri','type':'user'},
        {'id':'Label_cutshort','name':'JobAlerts/Cutshort','type':'user'}]}}
    class Response:
        status_code=200
        def __init__(self,data):self.data=data
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def iter_content(self,*args):yield json.dumps(self.data).encode()
    def get(url,params=None,**kwargs):
        assert kwargs['allow_redirects'] is False and kwargs['stream'] is True
        path=url.split('/users/me/')[1]
        if path in responses:return Response(responses[path])
        if path=='messages':return Response({'messages':[{'id':'abc' if params['labelIds']=='Label_naukri' else 'def'}]})
        provider='naukri' if path.endswith('abc') else 'cutshort'
        label='Label_'+provider
        if isinstance(params,list):data={'mimeType':'multipart/alternative','headers':headers(provider)}
        else:data={'mimeType':'multipart/alternative','headers':headers(provider),'parts':[payload(provider,'plain'),payload(provider,'html')]}
        # This untrusted content must not appear in any output or saved artifact.
        data['headers'].append({'name':'Subject','value':'PRIVATE CORRESPONDENCE DO NOT RETAIN'})
        return Response({'id':path.split('/')[-1],'labelIds':[label],'payload':data})
    import requests
    monkeypatch.setattr(requests,'get',get)
    args=SimpleNamespace(token_file=str(tmp_path/'token.json'),expected_account=config().account,
        naukri_label='JobAlerts/Naukri',cutshort_label='JobAlerts/Cutshort',
        manifest=str(tmp_path/'manifest.json'),runtime_config=str(tmp_path/'private'/'gmail_runtime.env'))
    asyncio.run(module.prepare(args))
    assert load_manifest(args.manifest)['providers']['naukri']['validated']
    runtime=Path(args.runtime_config);assert 'GMAIL_ENABLED=0' in runtime.read_text()
    assert runtime.stat().st_mode&0o777==0o600
    output=capsys.readouterr().out
    for file in tmp_path.rglob('*'):
        if file.is_file():output+=file.read_text()
    assert 'PRIVATE CORRESPONDENCE' not in output and 'synthetic-private-token' not in output
    assert not list(tmp_path.rglob('*.eml'))
