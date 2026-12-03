from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import parse_qsl


class AuthError(ValueError):
    pass


def validate_init_data(raw, bot_token, owner_id, now=None):
    now = time.time() if now is None else now
    if not isinstance(raw,str) or len(raw)>16384 or not bot_token or not owner_id:
        raise AuthError('Invalid credentials')
    try:
        pairs = parse_qsl(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=32)
        values = dict(pairs)
        if len(values)!=len(pairs): raise AuthError('Duplicate fields')
        signature = values.pop('hash')
        check = '\n'.join(f'{key}={value}' for key,value in sorted(values.items()))
        secret = hmac.new(b'WebAppData',bot_token.encode(),hashlib.sha256).digest()
        expected = hmac.new(secret,check.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected,signature): raise AuthError('Invalid signature')
        age = now-int(values['auth_date'])
        if age < -30 or age > 300: raise AuthError('Expired Telegram data')
        user = json.loads(values['user'])
        if type(user.get('id')) is not int or user['id']!=owner_id: raise AuthError('Owner only')
        return user['id']
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise AuthError('Invalid Telegram authentication') from exc


class Sessions:
    def __init__(self, bot_token, owner_id):
        self.key = hmac.new(bot_token.encode(),b'learnkeeper-map-session-v1',hashlib.sha256).digest()
        self.owner_id = owner_id

    def issue(self, now=None):
        now = time.time() if now is None else now
        data = f'{self.owner_id}:{int(now)+43200}:{secrets.token_urlsafe(16)}'.encode()
        body = base64.urlsafe_b64encode(data).decode().rstrip('=')
        return body+'.'+hmac.new(self.key,body.encode(),hashlib.sha256).hexdigest()

    def validate(self, token, now=None):
        now = time.time() if now is None else now
        try:
            if len(token)>256: return False
            body, signature = token.split('.')
            if not hmac.compare_digest(signature,hmac.new(self.key,body.encode(),hashlib.sha256).hexdigest()): return False
            owner, expiry, _ = base64.urlsafe_b64decode(body+'='*(-len(body)%4)).decode().split(':')
            return int(owner)==self.owner_id and now<int(expiry)<=now+43230
        except (ValueError, UnicodeError):
            return False
