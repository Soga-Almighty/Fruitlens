"""Low-level client for Supabase (Auth + Data API), shared by the account code (auth.py) and the data code (store.py).

Everything goes through the Flask server ("backend for frontend"): the browser never sees a Supabase key.

Supabase has two parts that matter here:
  /auth/v1   accounts: sign-up, passwords, e-mail codes, Google (OAuth + PKCE), tokens   (GoTrue)
  /rest/v1   the database as a REST API (PostgREST), protected by Row Level Security
"""
import base64
import json as jsonlib
import os
import time
from urllib.parse import urlencode

import requests

HTTP_TIMEOUT = 15
AUTH = "/auth/v1"
REST = "/rest/v1"
_cfg = {"at": 0.0, "data": None}  # cached /auth/v1/settings


def supabase_url():
    return os.environ.get("SUPABASE_URL", "").strip().rstrip("/")


def anon_key():
    """The publishable key (sb_publishable_...) or, in older projects, the legacy anon key (a long text starting eyJ)."""
    return os.environ.get("SUPABASE_ANON_KEY", "").strip()


class SupabaseError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def _jwt_payload(token):
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = jsonlib.loads(base64.urlsafe_b64decode(payload))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def jwt_exp(token):
    """Expiry (unix seconds) written inside a JWT. Not a security check: Supabase verifies the signature."""
    try:
        return int(_jwt_payload(token).get("exp") or 0)
    except (TypeError, ValueError):
        return 0


def _is_secret_key(key):
    """True for keys that must never be used by a web app: the new secret key or the legacy service_role key."""
    return key.startswith("sb_secret_") or _jwt_payload(key).get("role") == "service_role"


def call(method, path, *, json=None, params=None, token=None, headers=None, raw=False):
    """One call to Supabase.

    token: a user's access token (acts as that user, Row Level Security applies). Without it only the key is sent.
    raw:   return the JSON body as it is (database calls return lists); otherwise always a dict.
    """
    base, key = supabase_url(), anon_key()
    if not base.startswith(("http://", "https://")):
        raise SupabaseError(503, "Supabase is not configured. Add SUPABASE_URL to your .env file (see README).")
    if not key:
        raise SupabaseError(503, "Supabase is not configured. Add SUPABASE_ANON_KEY to your .env file (see README).")
    if _is_secret_key(key):
        raise SupabaseError(503, "SUPABASE_ANON_KEY contains a secret key (sb_secret_... or service_role). "
                                 "Use the publishable key instead: Supabase dashboard > Project Settings > API Keys.")
    all_headers = {"Accept": "application/json", "apikey": key}
    if token:
        all_headers["Authorization"] = f"Bearer {token}"
    all_headers.update(headers or {})
    try:
        resp = requests.request(method, base + path, json=json, params=params, headers=all_headers,
                                timeout=HTTP_TIMEOUT, allow_redirects=False)
    except requests.RequestException:
        raise SupabaseError(502, "Could not reach Supabase. Check SUPABASE_URL and your internet connection.")
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400:
        err = data if isinstance(data, dict) else {}
        simple = err.get("error") if isinstance(err.get("error"), str) else ""
        message = err.get("msg") or err.get("message") or err.get("error_description") or simple or ""
        # Auth errors carry "error_code" (text) and a numeric "code"; database errors carry a text "code" (PGRST..., 42501).
        code = err.get("error_code") or (err.get("code") if isinstance(err.get("code"), str) else None) or simple or None
        raise SupabaseError(resp.status_code, message, code)
    if raw:
        return data if data is not None else []
    return data if isinstance(data, dict) else {}


def friendly(e, ctx=""):
    """Turn a Supabase error into a short English message for the user."""
    s, m, c = e.status, (e.message or "").strip(), (e.code or "")
    low = m.lower()
    if s in (502, 503):
        return m
    if c == "email_address_not_authorized":
        return ("Supabase's built-in e-mail service only sends to your own team. "
                "Set up custom SMTP in Supabase (Authentication > Emails > SMTP Settings) to e-mail everybody.")
    if c in ("over_email_send_rate_limit", "over_request_rate_limit", "over_sms_send_rate_limit") or s == 429:
        return "Too many attempts. Please wait a few minutes and try again."
    if c == "email_address_invalid":
        return "This email address is not accepted. Please use another one."
    if c in ("user_already_exists", "email_exists"):
        return "This email is already registered. Please sign in."
    if c == "email_not_confirmed":
        return "Please verify your email first."
    if c == "invalid_credentials" or (ctx == "login" and s in (400, 401)):
        return "Incorrect email or password."
    if c == "same_password":
        return "The new password must be different from your current one."
    if c == "weak_password":
        return "That password was rejected as too weak. Request a new code and choose a stronger password."
    if c in ("signup_disabled", "email_provider_disabled") or (s == 403 and "signup" in low):
        return "New sign-ups are disabled for this project."
    if c in ("flow_state_not_found", "flow_state_expired", "bad_code_verifier"):
        return "Your sign-in session expired. Please try again."
    if ctx == "verify" and (c == "otp_expired" or s in (400, 401, 403, 404, 410, 422)):
        return "That code is invalid or has expired."
    if ctx == "oauth" and s >= 400:
        return "Google sign-in is not set up in Supabase yet (Authentication > Sign In / Providers > Google)."
    return m or f"Supabase returned an error (HTTP {s})."


def password_min_length():
    try:
        return max(6, int(os.environ.get("PASSWORD_MIN_LENGTH", "8")))
    except ValueError:
        return 8


def password_problem(pw, cfg=None):
    """Check a password against our own minimum length; None when it is fine. Supabase may add stricter rules."""
    n = password_min_length()
    return f"Password needs at least {n} characters." if len(pw) < n else None


def public_config(force=False):
    """Supabase's public auth settings (is Google on, is e-mail confirmation required). Cached 60 s."""
    if not force and _cfg["data"] and time.time() - _cfg["at"] < 60:
        return _cfg["data"]
    data = call("GET", f"{AUTH}/settings")
    external = data.get("external") or {}
    out = {"google": bool(external.get("google")),
           "require_verification": not data.get("mailer_autoconfirm", False),
           "signup_disabled": bool(data.get("disable_signup"))}
    _cfg.update(at=time.time(), data=out)
    return out


# --------------------------------------------------------------------------- #
# Accounts. Every function returns a Supabase session: {access_token, refresh_token, user, ...}
# --------------------------------------------------------------------------- #
def sign_up(email, password, name):
    """Create an account. Returns a session when e-mail confirmation is off, otherwise {"verify": True}."""
    res = call("POST", f"{AUTH}/signup", json={"email": email, "password": password, "data": {"name": name}})
    if res.get("access_token"):
        return res
    user = res if res.get("id") else (res.get("user") or {})
    # With confirmation on, Supabase answers the same for an e-mail that already has an account, but with no identities.
    if user.get("identities") == []:
        raise SupabaseError(409, "This email is already registered. Please sign in.", "user_already_exists")
    return {"verify": True}


def sign_in_password(email, password):
    return call("POST", f"{AUTH}/token", params={"grant_type": "password"}, json={"email": email, "password": password})


def verify_signup_code(email, code):
    """Swap the code from the confirmation e-mail for a session."""
    try:
        return call("POST", f"{AUTH}/verify", json={"type": "email", "email": email, "token": code})
    except SupabaseError as e:
        if e.code == "validation_failed":  # an older Supabase that only knows the type "signup"
            return call("POST", f"{AUTH}/verify", json={"type": "signup", "email": email, "token": code})
        raise


def resend_signup(email):
    call("POST", f"{AUTH}/resend", json={"type": "signup", "email": email})


def recover(email):
    """E-mail a password-reset code. Supabase answers the same whether or not the address has an account."""
    call("POST", f"{AUTH}/recover", json={"email": email})


def verify_recovery_code(email, code):
    return call("POST", f"{AUTH}/verify", json={"type": "recovery", "email": email, "token": code})


def update_password(access_token, new_password):
    call("PUT", f"{AUTH}/user", json={"password": new_password}, token=access_token)
    try:  # end the short-lived recovery session (and any other session of this user: the password changed)
        call("POST", f"{AUTH}/logout", token=access_token)
    except SupabaseError:
        pass


def refresh(refresh_token):
    return call("POST", f"{AUTH}/token", params={"grant_type": "refresh_token"}, json={"refresh_token": refresh_token})


def oauth_url(redirect_to, code_challenge):
    """Where to send the browser to start "Continue with Google" (PKCE: only the challenge goes out)."""
    query = urlencode({"provider": "google", "redirect_to": redirect_to, "code_challenge": code_challenge,
                       "code_challenge_method": "s256", "prompt": "select_account"})
    return f"{supabase_url()}{AUTH}/authorize?{query}"


def oauth_exchange(code, verifier):
    return call("POST", f"{AUTH}/token", params={"grant_type": "pkce"},
                json={"auth_code": code, "code_verifier": verifier})
