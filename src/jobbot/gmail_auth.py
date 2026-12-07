"""Read-only Gmail OAuth with secret-safe errors and unattended token refresh."""
import asyncio
import json
import os
from pathlib import Path
import tempfile

SCOPE = 'https://www.googleapis.com/auth/gmail.readonly'
TOKEN_URI = 'https://oauth2.googleapis.com/token'


class GmailAuthError(Exception):
    pass


def secure_write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise GmailAuthError('Refusing a symbolic-link token destination')
    fd, temporary = tempfile.mkstemp(prefix='.oauth-', dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as handle:
            handle.write(value)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def refresh_request():
    from google.auth.transport.requests import Request
    request = Request()
    def bounded(url, method='GET', body=None, headers=None, timeout=15, **kwargs):
        if url != TOKEN_URI:
            raise GmailAuthError('OAuth refresh endpoint is not permitted')
        return request(url, method=method, body=body, headers=headers, timeout=15, **kwargs)
    return bounded


class TokenProvider:
    def __init__(self, token_file='', token_json=''):
        self.token_file, self.token_json = token_file, token_json
        self.credentials = None
        self._lock = asyncio.Lock()

    async def token(self, *, force_refresh=False):
        async with self._lock:
            try:
                from google.oauth2.credentials import Credentials
                if self.credentials is None:
                    raw = self.token_json or Path(self.token_file).read_text()
                    data = json.loads(raw)
                    if set(data.get('scopes', [])) != {SCOPE} or data.get('token_uri') != TOKEN_URI:
                        raise GmailAuthError('Token must grant only Gmail read-only access')
                    if not data.get('refresh_token'):
                        raise GmailAuthError('An offline refresh token is required')
                    self.credentials = Credentials.from_authorized_user_info(data, scopes=[SCOPE])
                if force_refresh or not self.credentials.valid:
                    await asyncio.to_thread(self.credentials.refresh, refresh_request())
                    if set(self.credentials.granted_scopes or [SCOPE]) != {SCOPE}:
                        raise GmailAuthError('Unexpected OAuth scopes')
                return self.credentials.token
            except Exception:
                raise GmailAuthError('Gmail authorization unavailable; reauthorize locally if required') from None
