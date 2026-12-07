"""One-time local Personal-mode OAuth; never starts the bot or modifies Gmail."""
import argparse
import hashlib
import json
import logging
from pathlib import Path

from jobbot.gmail_auth import SCOPE, TOKEN_URI, secure_write, refresh_request


def main(args):
    # OAuth callback/request URLs can contain authorization codes. Suppress library logs.
    logging.disable(logging.CRITICAL)
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        import requests
        data=json.loads(Path(args.client_file).read_text())
        client=data.get('installed',{})
        if (client.get('token_uri')!=TOKEN_URI or client.get('auth_uri') not in
                {'https://accounts.google.com/o/oauth2/auth','https://accounts.google.com/o/oauth2/v2/auth'}):
            raise ValueError('An official Google Desktop OAuth client is required')
        flow=InstalledAppFlow.from_client_config(data,[SCOPE],autogenerate_code_verifier=True)
        credentials=flow.run_local_server(host='127.0.0.1',port=0,open_browser=True,
            authorization_prompt_message='Complete read-only authorization in the browser.',
            success_message='Authorization received. You may close this window.',
            access_type='offline',prompt='consent',include_granted_scopes='false',timeout_seconds=300)
        if not credentials.refresh_token:raise ValueError('Offline refresh token missing')
        credentials.refresh(refresh_request())
        if set(credentials.granted_scopes or credentials.scopes or [])!={SCOPE}:
            raise ValueError('Unexpected OAuth scope grant')
        response=requests.get('https://gmail.googleapis.com/gmail/v1/users/me/profile',
            headers={'Authorization':'Bearer '+credentials.token},timeout=15,allow_redirects=False)
        if response.status_code!=200 or response.json().get('emailAddress','').lower()!=args.expected_account.lower():
            raise ValueError('Dedicated mailbox verification failed')
        response=requests.get('https://gmail.googleapis.com/gmail/v1/users/me/labels',
            headers={'Authorization':'Bearer '+credentials.token},timeout=15,allow_redirects=False)
        if response.status_code!=200:raise ValueError('Label verification failed')
        labels=response.json().get('labels',[])
        selected={}
        for provider,name in [('naukri',args.naukri_label),('cutshort',args.cutshort_label)]:
            matches=[row['id'] for row in labels if row.get('name')==name and row.get('type')=='user']
            if len(matches)!=1:raise ValueError('Create both dedicated job-alert labels first')
            selected[provider]=matches[0]
        if len(set(selected.values()))!=2:raise ValueError('Distinct provider labels are required')
        token=json.loads(credentials.to_json())
        token.update(jobbot_refresh_verified=True,
            jobbot_account_sha256=hashlib.sha256(args.expected_account.lower().encode()).hexdigest())
        secure_write(args.token_file,json.dumps(token))
        print('Gmail read-only authorization, dedicated mailbox and unattended refresh verified. Token saved privately.')
        for provider,identifier in selected.items():
            print('GMAIL_'+provider.upper()+'_LABEL_ID='+identifier)
    except Exception as exc:
        raise SystemExit('Authorization stopped: '+type(exc).__name__+'; credential details redacted') from None


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client-file',required=True)
    parser.add_argument('--token-file',default='.secrets/gmail_token.json')
    parser.add_argument('--expected-account',required=True)
    parser.add_argument('--naukri-label',default='JobAlerts/Naukri')
    parser.add_argument('--cutshort-label',default='JobAlerts/Cutshort')
    main(parser.parse_args())
