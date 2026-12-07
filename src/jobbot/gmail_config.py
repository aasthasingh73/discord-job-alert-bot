from dataclasses import dataclass, field
import os
import hashlib
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class GmailConfig:
    enabled: bool = False
    account: str = field(default='', repr=False)
    naukri_label: str = ''
    cutshort_label: str = ''
    token_file: str = ''
    token_json: str = field(default='', repr=False)
    parser_manifest: str = ''

    @classmethod
    def from_env(cls):
        return cls(os.environ.get('GMAIL_ENABLED') == '1',
            os.environ.get('GMAIL_EXPECTED_ACCOUNT', '').strip().lower(),
            os.environ.get('GMAIL_NAUKRI_LABEL_ID', '').strip(),
            os.environ.get('GMAIL_CUTSHORT_LABEL_ID', '').strip(),
            os.environ.get('GMAIL_OAUTH_TOKEN_FILE', '').strip(),
            os.environ.get('GMAIL_OAUTH_TOKEN_JSON', '').strip(),
            os.environ.get('GMAIL_PARSER_MANIFEST', '').strip())

    @property
    def labels(self):
        return {'naukri':self.naukri_label, 'cutshort':self.cutshort_label}

    def configured(self):
        return bool(self.enabled and self.account and self.account.endswith('@gmail.com')
                    and all(re.fullmatch(r'Label_[A-Za-z0-9_-]+', label) for label in self.labels.values())
                    and len(set(self.labels.values())) == 2
                    and (self.token_file or self.token_json) and self.parser_manifest)

    def authorization_verified(self):
        try:
            data=json.loads(self.token_json or Path(self.token_file).read_text())
            return bool(data.get('jobbot_refresh_verified') is True and data.get('refresh_token')
                and data.get('jobbot_account_sha256') == hashlib.sha256(self.account.encode()).hexdigest()
                and set(data.get('scopes', [])) == {'https://www.googleapis.com/auth/gmail.readonly'})
        except (ValueError,OSError,TypeError,AttributeError):
            return False
