"""Login throttling, OTP expiry, secure cookies, response headers."""
import os, time
from . import db

def throttle(key, limit, window=900):
    """True if the caller is still within `limit` attempts per `window` seconds. Uses real time, not the demo clock."""
    now = time.time()
    db.q("delete from throttle where ts < ?", now - window)
    if db.one("select count(*) n from throttle where k=?", key)["n"] >= limit:
        return False
    db.insert("throttle", k=key, ts=now)
    return True

def clear(key):
    db.q("delete from throttle where k=?", key)

OTP_TTL = 600

def otp_issue(uid):
    db.set_meta(f"otp_at:{uid}", time.time())

def otp_fresh(uid):
    t = db.get_meta(f"otp_at:{uid}")
    return t is None or time.time() - float(t) <= OTP_TTL

def configure(app):
    secure = os.environ.get("CP_INSECURE_COOKIES") != "1"
    app.config.update(SESSION_COOKIE_SECURE=secure, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=3600)

    @app.after_request
    def headers(r):
        r.headers.setdefault("X-Content-Type-Options", "nosniff")
        r.headers.setdefault("X-Frame-Options", "DENY")
        r.headers.setdefault("Referrer-Policy", "same-origin")
        r.headers.setdefault("Content-Security-Policy",
                             "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; style-src 'self' 'unsafe-inline'")
        r.headers.setdefault("Cache-Control", "no-store")
        return r
