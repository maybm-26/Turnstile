from contextlib import contextmanager
from functools import wraps
import inspect
import json
import os
from urllib import error, request


class TurnstileBusy(Exception):
    pass


class TurnstileClient:
    def __init__(self, base_url='http://127.0.0.1:8765', api_key=None):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key if api_key is not None else os.environ.get('TURNSTILE_API_KEY')

    def _post(self, path, payload):
        body = json.dumps(payload).encode('utf-8')
        headers = {'Content-Type': 'application/json'}
        if self.api_key:
            headers['Authorization'] = f'Bearer {self.api_key}'
        req = request.Request(
            f'{self.base_url}{path}',
            data=body,
            headers=headers,
            method='POST',
        )
        try:
            with request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except error.HTTPError as exc:
            detail = exc.read().decode('utf-8')
            if exc.code == 409:
                raise TurnstileBusy(detail) from exc
            raise RuntimeError(f'Turnstile error {exc.code}: {detail}') from exc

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
            except Exception:
                pass

    def guard(self, resource, owner='agent-worker', ttl=10.0):
        """1-line decorator for LangGraph, CrewAI, or MCP write tools.
        Supports dynamic keys from function arguments, e.g. resource='stripe:refund:{customer_id}'
        """
        def decorator(fn):
            sig = inspect.signature(fn)

            @wraps(fn)
            def wrapper(*args, **kwargs):
                bound = sig.bind_partial(*args, **kwargs)
                bound.apply_defaults()
                res_key = resource.format(**bound.arguments)
                with self.lock(res_key, owner=owner, ttl=ttl):
                    return fn(*args, **kwargs)

            return wrapper
        return decorator
