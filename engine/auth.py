"""Официальный OAuth-клиент для использования плана ChatGPT на Windows."""

import base64
import ctypes
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import uuid
import webbrowser
from contextlib import closing
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
import requests

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN = ISSUER + "/api/accounts/oauth/token"
GRANT = "chatgpt.tokens.use.direct"


class SignInRequired(RuntimeError):
    pass


class UnsupportedResponseFormat(RuntimeError):
    pass


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect(data, decrypt=False):
    source = ctypes.create_string_buffer(data)
    incoming = Blob(len(data), ctypes.cast(source, ctypes.c_void_p))
    result = Blob()
    api = ctypes.windll.crypt32
    operation = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not operation(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(result)):
        raise RuntimeError("Windows не предоставила доступ к защищённому хранилищу учётной записи.")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


def check_response(response):
    if 200 <= response.status_code < 300:
        return
    try:
        error = response.json().get("error", {})
        code = error.get("code") or error.get("type") if isinstance(error, dict) else str(error)
        param = error.get("param") if isinstance(error, dict) else None
    except ValueError:
        code = param = None
    if (
        response.status_code == 400
        and code in ("unsupported_value", "unsupported_parameter")
        and param
        in (
            "text.format",
            "text.format.type",
            "text",
        )
    ):
        raise UnsupportedResponseFormat("Выбранная модель не поддерживает формат ответа.")
    if response.status_code == 401 or code == "invalid_grant":
        raise SignInRequired("Сессия ChatGPT истекла. Войдите ещё раз.")
    if response.status_code == 429 or "usage_limit" in str(code):
        raise RuntimeError("Достигнут лимит ChatGPT. Проверьте расход в настройках подписки.")
    raise RuntimeError(f"OpenAI отклонила запрос (HTTP {response.status_code}).")


def exchange(fields):
    response = requests.post(TOKEN, data={**fields, "resource": RESOURCE}, timeout=30, allow_redirects=False)
    check_response(response)
    return response.json()


def read_answer(lines):
    deltas = []
    for line in lines:
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            break
        event = json.loads(payload)
        kind = event.get("type")
        if kind == "response.output_text.delta":
            deltas.append(event["delta"])
        if kind in ("error", "response.failed", "response.incomplete"):
            code = (event.get("response", {}).get("error") or event).get("code", kind)
            if code in ("subscription_sharing_usage_limit_exceeded", "rate_limit_exceeded"):
                raise RuntimeError(
                    "Достигнут лимит ChatGPT. Возобновите генерацию после восстановления лимита."
                )
            raise RuntimeError("ChatGPT прервал ответ. Проверьте доступ и лимит подписки.")
        if kind == "response.completed":
            output = event["response"].get("output", [])
            text = "".join(
                p["text"]
                for item in output
                if item.get("type") == "message"
                for p in item["content"]
                if p.get("type") == "output_text"
            )
            answer = text or "".join(deltas)
            if answer.strip():
                return answer.strip()
            raise RuntimeError("ChatGPT завершил запрос без текста.")
    raise RuntimeError("Соединение оборвалось до подтверждения ответа ChatGPT.")


class ChatGPT:
    def __init__(self, root):
        self.path = root / "account.sqlite3"
        with closing(self.db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS accounts
                    (client TEXT PRIMARY KEY, subject TEXT NOT NULL, email TEXT NOT NULL, secret BLOB);
                CREATE TABLE IF NOT EXISTS verified_models (client TEXT PRIMARY KEY, models TEXT NOT NULL);
            """)
            db.execute("INSERT OR IGNORE INTO settings VALUES ('host',?)", ("urn:uuid:" + str(uuid.uuid4()),))

    def db(self):
        return sqlite3.connect(self.path, timeout=60)

    def accounts(self):
        with closing(self.db()) as db:
            active = db.execute("SELECT value FROM settings WHERE key='active'").fetchone()
            return {
                "active": active[0] if active else "",
                "accounts": [
                    {"id": c, "label": f"{e} · {c[-6:]}", "signedIn": bool(s)}
                    for c, e, s in db.execute(
                        "SELECT client,email,secret IS NOT NULL FROM accounts ORDER BY email"
                    )
                ],
            }

    def remembered_models(self):
        with closing(self.db()) as db:
            row = db.execute("""SELECT m.models FROM verified_models m
                JOIN accounts a ON a.client=m.client JOIN settings s ON a.client=s.value
                WHERE s.key='active' AND a.secret IS NOT NULL""").fetchone()
        return json.loads(row[0]) if row else []

    def login(self, client="", notify=lambda text: None):
        with closing(self.db()) as db:
            host = db.execute("SELECT value FROM settings WHERE key='host'").fetchone()[0]
            prior = db.execute("SELECT subject,email FROM accounts WHERE client=?", (client,)).fetchone()
        if client and not prior:
            raise ValueError("Выберите сохранённую учётную запись.")
        state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        callback = {}

        class Handler(BaseHTTPRequestHandler):
            timeout = 5

            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                fields = parse_qs(url.query)
                if url.path != "/auth/callback" or not hmac.compare_digest(
                    fields.get("state", [""])[0], state
                ):
                    self.send_error(400)
                    return
                callback.update({k: v[0] for k, v in fields.items()})
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write("Вернитесь в StreamClip AI для проверки подключения.".encode())

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.timeout = 0.5
            uri = f"http://127.0.0.1:{server.server_port}/auth/callback"
            params = {
                "client_id": client or "dynamic_agent_client",
                "ext_agent_host_id": host,
                "response_type": "code",
                "redirect_uri": uri,
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
                "scope": "openid profile email offline_access resource.invoke " + GRANT,
            }
            if prior:
                params["login_hint"] = prior[1]
            else:
                params["agent_name_hint"] = "StreamClip AI"
            url = ISSUER + "/api/accounts/authorize?" + urlencode(params)
            if not webbrowser.open(url):
                raise RuntimeError("Не удалось открыть системный браузер для входа.")
            notify("Завершите вход в ChatGPT в браузере.")
            deadline = time.monotonic() + 600
            while not callback and time.monotonic() < deadline:
                server.handle_request()
        if not callback:
            raise RuntimeError("Время ожидания входа истекло. Откройте вход снова.")
        if callback.get("error") or not callback.get("code"):
            raise RuntimeError("ChatGPT не предоставил доступ к подписке.")
        issued = callback.get("client_id", client)
        if not issued or issued == "dynamic_agent_client" or (client and issued != client):
            raise RuntimeError("OpenAI не подтвердила регистрацию клиента.")
        tokens = exchange(
            {
                "grant_type": "authorization_code",
                "client_id": issued,
                "code": callback["code"],
                "code_verifier": verifier,
                "redirect_uri": uri,
            }
        )
        key = jwt.PyJWKClient(ISSUER + "/.well-known/jwks.json", timeout=20).get_signing_key_from_jwt(
            tokens["id_token"]
        )
        claims = jwt.decode(
            tokens["id_token"],
            key.key,
            algorithms=["RS256"],
            issuer=ISSUER,
            audience=issued,
            options={"require": ["exp", "nonce", "sub", "aud", "iss"]},
        )
        if not hmac.compare_digest(claims["nonce"], nonce) or (prior and prior[0] != claims["sub"]):
            raise RuntimeError("Не удалось подтвердить личность владельца подписки.")
        if GRANT not in tokens.get("scope", "").split():
            raise RuntimeError("Разрешите StreamClip AI использовать лимит плана ChatGPT.")
        tokens["expires"] = time.time() + tokens["expires_in"]
        with closing(self.db()) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO accounts VALUES (?,?,?,?)",
                (issued, claims["sub"], claims.get("email", "ChatGPT"), protect(json.dumps(tokens).encode())),
            )
            db.execute("INSERT OR REPLACE INTO settings VALUES ('active',?)", (issued,))
            db.execute("DELETE FROM verified_models WHERE client=?", (issued,))

    def access(self):
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT client,secret FROM accounts JOIN settings ON client=value WHERE key='active'"
            ).fetchone()
            if not row or not row[1]:
                raise RuntimeError("Сначала войдите через ChatGPT и разрешите использование подписки.")
            client, data = row
            tokens = json.loads(protect(data, True))
            if tokens["expires"] < time.time() + 90:
                try:
                    fresh = exchange(
                        {
                            "grant_type": "refresh_token",
                            "client_id": client,
                            "refresh_token": tokens["refresh_token"],
                        }
                    )
                except SignInRequired:
                    db.execute("UPDATE accounts SET secret=NULL WHERE client=?", (client,))
                    db.execute("DELETE FROM verified_models WHERE client=?", (client,))
                    db.commit()
                    raise
                tokens.update(fresh, expires=time.time() + fresh["expires_in"])
                db.execute(
                    "UPDATE accounts SET secret=? WHERE client=?",
                    (protect(json.dumps(tokens).encode()), client),
                )
            if GRANT not in tokens["scope"].split():
                raise RuntimeError("Доступ к плану ChatGPT отключён.")
            return tokens["access_token"]

    def models(self):
        response = requests.get(
            RESOURCE + "/models",
            headers={"Authorization": "Bearer " + self.access()},
            timeout=30,
            allow_redirects=False,
        )
        check_response(response)
        return [
            m["slug"]
            for m in response.json()["models"]
            if m.get("visibility") == "list" and m["slug"].startswith("gpt-")
        ]

    def ask(self, model, instructions, content, *, output_format=None):
        body = {
            "model": model,
            "instructions": instructions,
            "input": [{"role": "user", "content": content}],
            "stream": True,
            "store": False,
        }
        if output_format is not None:
            body["text"] = {"format": output_format}
        while True:
            with requests.post(
                RESOURCE + "/responses",
                headers={"Authorization": "Bearer " + self.access()},
                json=body,
                stream=True,
                allow_redirects=False,
                timeout=(20, 240),
            ) as response:
                try:
                    check_response(response)
                except UnsupportedResponseFormat:
                    if "text" not in body:
                        raise
                    body = {k: v for k, v in body.items() if k != "text"}
                    continue
                return read_answer(response.iter_lines())

    def verify(self):
        client = self.accounts()["active"]
        models = self.models()
        if not models:
            raise RuntimeError("В этой учётной записи нет доступной модели GPT.")
        challenge = secrets.token_hex(4)
        result = self.ask(models[0], "Верни в точности строку пользователя.", challenge)
        if not hmac.compare_digest(result.encode(), challenge.encode()):
            raise RuntimeError("Ответ модели не прошёл контрольную проверку.")
        if client:
            with closing(self.db()) as db, db:
                saved = db.execute(
                    """INSERT OR REPLACE INTO verified_models(client,models)
                    SELECT a.client,? FROM accounts a JOIN settings s ON a.client=s.value
                    WHERE s.key='active' AND a.client=? AND a.secret IS NOT NULL""",
                    (json.dumps(models), client),
                )
                if not saved.rowcount:
                    raise RuntimeError("Аккаунт сменился во время проверки. Проверьте выбранный аккаунт.")
        return models

    def logout(self):
        confirmed = True
        with closing(self.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT client,secret FROM accounts JOIN settings ON client=value WHERE key='active'"
            ).fetchone()
            if row and row[1]:
                tokens = json.loads(protect(row[1], True))
                for attempt in range(2):
                    try:
                        response = requests.post(
                            ISSUER + "/api/accounts/oauth/revoke",
                            data={
                                "token": tokens["refresh_token"],
                                "token_type_hint": "refresh_token",
                                "client_id": row[0],
                            },
                            timeout=8,
                            allow_redirects=False,
                        )
                        confirmed = response.status_code == 200
                    except requests.RequestException:
                        confirmed = False
                    if confirmed:
                        break
                    if not attempt:
                        time.sleep(1)
                db.execute("UPDATE accounts SET secret=NULL WHERE client=?", (row[0],))
                db.execute("DELETE FROM verified_models WHERE client=?", (row[0],))
            db.execute("DELETE FROM settings WHERE key='active'")
        return (
            "Вы вышли из ChatGPT."
            if confirmed
            else "Локальный выход завершён. Проверьте отзыв доступа в настройках ChatGPT."
        )
