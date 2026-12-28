from contextlib import contextmanager
from functools import wraps
import inspect
import json
import os
import urllib.error
import urllib.request


class TurnstileError(Exception):
    pass


class TurnstileBusy(TurnstileError):
    pass


class TurnstileStaleToken(TurnstileError):
    pass


class TurnstileQuotaExceeded(TurnstileError):
    pass


class TurnstileAuthError(TurnstileError):
    pass


class TurnstileClient:
    def __init__(self, base_url='https://onrender.com', api_key=None, timeout=10.0):
        self.base_url = base_url.rstrip('/')
        self.api_key = (api_key if api_key is not None else os.environ.get('TURNSTILE_API_KEY', '')).strip()
        self.timeout = timeout

    def _headers(self):
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        return headers

    def _post(self, path, payload):
        req = urllib.request.Request(
            f'{self.base_url}{path}',
            data=json.dumps(payload).encode('utf-8'),
            headers=self._headers(),
            method='POST',
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode('utf-8')
            msg = json.loads(body).get('error', body) if body else str(exc)
            if exc.code == 401:
                raise TurnstileAuthError(msg) from exc
            if exc.code == 402:
                raise TurnstileQuotaExceeded(msg) from exc
            if exc.code == 409:
                if 'stale' in msg.lower() or 'expired' in msg.lower() or 'older' in msg.lower():
                    raise TurnstileStaleToken(msg) from exc
                raise TurnstileBusy(msg) from exc
            raise TurnstileError(msg) from exc

    def create_workspace(self, name='default-workspace'):
        res = self._post('/workspaces', {'name': name})
        if res.get('api_key'):
            self.api_key = res['api_key']
        return res

    def acquire(self, resource, owner, ttl=5.0):
        return self._post('/acquire', {'resource': resource, 'owner': owner, 'ttl': ttl})

    def release(self, resource, owner, token):
        return self._post('/release', {'resource': resource, 'owner': owner, 'token': token})

    def demo_write(self, resource, owner, token, value):
        return self._post('/demo-write', {'resource': resource, 'owner': owner, 'token': token, 'value': value})

    @contextmanager
    def lock(self, resource, owner, ttl=5.0):
        lease = self.acquire(resource, owner, ttl=ttl)
        try:
            yield lease
        finally:
            try:
                self.release(resource, owner, lease['token'])
            except TurnstileError:
                pass

    def guard(self, resource, owner='agent-worker', ttl=10.0):
        def decorator(fn):
            sig = inspect.signature(fn)

            @wraps(fn)
            def wrapper(*args, **kwargs):
                bound = sig.bind_partial(*args, **kwargs)
                bound.apply_defaults()
                resolved_resource = resource.format(**bound.arguments)
                with self.lock(resolved_resource, owner=owner, ttl=ttl):
                    return fn(*args, **kwargs)

            return wrapper

        return decorator
