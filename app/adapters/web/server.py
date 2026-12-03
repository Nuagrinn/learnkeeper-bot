"""Internal-only HTTP server. Production ingress MUST be an HTTPS proxy.

Unix socket is preferred. The development TCP listener is loopback-only.
No migrations, git commands, agents or Telegram polling run in this process.
"""
from __future__ import annotations

import json
import logging
import os
import socketserver
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from app.config import load_settings
from app.features.learning_map.service import LearningMapService
from .auth import Sessions, AuthError, validate_init_data

BASE = '/learning-map/'
STATIC = Path(__file__).resolve().parents[3] / 'web' / 'learning-map'
log = logging.getLogger(__name__)


def handler_for(settings):
    sessions = Sessions(settings.telegram_bot_token, settings.tg_user_id)
    service = LearningMapService(settings.db_path,settings.tg_user_id,settings.learning_map_bot_username)
    url = urlsplit(settings.learning_map_url)
    origin = f'{url.scheme}://{url.netloc}'

    class Handler(BaseHTTPRequestHandler):
        server_version = 'LearnKeeper'
        sys_version = ''

        def setup(self):
            super().setup()
            self.connection.settimeout(15)

        def log_message(self, fmt, *args):
            # Never log query strings, initData, cookies, answers or user IDs.
            pass

        def send(self, code, body, content_type='application/json; charset=utf-8', extra=()):
            if not isinstance(body,bytes): body = json.dumps(body,ensure_ascii=False).encode()
            self.send_response(code)
            for key,value in [('Content-Type',content_type),('Content-Length',str(len(body))),
                ('Cache-Control','no-store'),('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
                ('Content-Security-Policy',"default-src 'self'; script-src 'self' https://telegram.org; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors https://web.telegram.org https://*.web.telegram.org"),
                ('Permissions-Policy','camera=(), microphone=(), geolocation=()'),*extra]:
                self.send_header(key,value)
            self.end_headers(); self.wfile.write(body)

        def authorized(self):
            try:
                bearer = self.headers.get('Authorization','')
                if bearer.startswith('Bearer '):
                    return sessions.validate(bearer[7:])
                cookie = SimpleCookie(self.headers.get('Cookie',''))
                return 'lk_map' in cookie and sessions.validate(cookie['lk_map'].value)
            except CookieError:
                return False

        def do_GET(self):
            path = urlsplit(self.path)
            if path.path==BASE.rstrip('/'):
                return self.send(308,b'',extra=[('Location',BASE)])
            static = {BASE:('index.html','text/html; charset=utf-8'),BASE+'app.js':('app.js','application/javascript; charset=utf-8'),BASE+'style.css':('style.css','text/css; charset=utf-8')}
            if path.path in static:
                name,mime = static[path.path]
                return self.send(200,(STATIC/name).read_bytes(),mime)
            if path.path==BASE+'healthz': return self.send(200,{'status':'ok'})
            if path.path not in (BASE+'api/state',BASE+'api/node'): return self.send(404,{'error':'Не найдено'})
            if not self.authorized(): return self.send(401,{'error':'Открой карту из своего бота.'})
            try:
                params = parse_qs(path.query,max_num_fields=8)
                if any(len(v)!=1 for v in params.values()): raise ValueError('Некорректный запрос')
                node = params.get('id',[None])[0] if path.path.endswith('/node') else None
                if path.path.endswith('/node') and (not node or len(node)>200): raise ValueError('Нужен ID узла')
                offset = int(params.get('offset',['0'])[0])
                if not 0<=offset<=1000000: raise ValueError('Некорректная страница')
                return self.send(200,service.state(node,offset))
            except KeyError:
                return self.send(404,{'error':'Узел не найден в каталоге и истории.'})
            except ValueError:
                return self.send(400,{'error':'Карта ещё не готова либо запрос устарел. Открой её заново из бота.'})
            except Exception:
                log.exception('Map read failed')
                return self.send(503,{'error':'Не удалось прочитать карту. Попробуй чуть позже.'})

        def do_POST(self):
            if urlsplit(self.path).path!=BASE+'api/auth': return self.send(404,{'error':'Не найдено'})
            if self.headers.get('Origin') not in (None,origin): return self.send(403,{'error':'Недопустимый источник'})
            try:
                if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length',[]))!=1: raise ValueError()
                size = int(self.headers.get('Content-Length','0'))
                if not 0<size<=20000 or self.headers.get('Content-Type','').split(';')[0]!='application/json': raise ValueError()
                body = json.loads(self.rfile.read(size))
                validate_init_data(body.get('initData'),settings.telegram_bot_token,settings.tg_user_id)
                token = sessions.issue()
                cookie = f'lk_map={token}; Path={BASE}; HttpOnly; Secure; SameSite=Strict; Max-Age=43200'
                # Telegram Web may embed the app where third-party cookies are
                # blocked. The client keeps this bearer only in page memory.
                return self.send(200,{'ok':True,'session':token},extra=[('Set-Cookie',cookie)])
            except (ValueError,TypeError,AttributeError,AuthError):
                return self.send(401,{'error':'Вход доступен владельцу через Telegram. Закрой карту и открой снова.'})

    return Handler


if hasattr(socketserver,'UnixStreamServer'):
    class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True


def main():
    settings = load_settings()
    if not settings.learning_map_enabled or not settings.tg_user_id or not settings.telegram_bot_token:
        raise SystemExit('Learning map is disabled or owner credentials are missing')
    handler = handler_for(settings)
    socket_path = os.environ.get('LEARNING_MAP_SOCKET')
    if socket_path:
        if not hasattr(socketserver,'UnixStreamServer'):
            raise SystemExit('Unix sockets are not supported on this platform')
        path = Path(socket_path)
        if path.exists():
            if not path.is_socket(): raise SystemExit('Refusing to replace a non-socket file')
            path.unlink()
        server = UnixServer(str(path),handler)
        path.chmod(0o660)
    else:
        server = ThreadingHTTPServer(('127.0.0.1',int(os.environ.get('LEARNING_MAP_PORT','8787'))),handler)
    with server:
        server.serve_forever()


if __name__=='__main__':
    main()
