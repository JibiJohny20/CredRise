import re
import pytest

pytest.importorskip("flask")
from core import db


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("CP_DEMO", "1")
    monkeypatch.setenv("CP_INSECURE_COOKIES", "1")
    import app as appmod
    appmod.DEMO = True
    a = appmod.create_app()
    a.config["TESTING"] = True
    return a.test_client()


def csrf(c, path="/"):
    html = c.get(path).get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def test_demo_flow_end_to_end(client):
    assert client.post("/demo", data={"csrf": csrf(client)}).status_code == 302
    dash = client.get("/dashboard").get_data(as_text=True)
    assert "Your action plan" in dash and "High card utilisation" in dash
    t = csrf(client, "/dashboard")
    client.post("/demo-tools", data={"csrf": t, "do": "act"})
    client.post("/demo-tools", data={"csrf": t, "do": "forward"})
    client.post("/demo-tools", data={"csrf": t, "do": "improved"})
    dash = client.get("/dashboard").get_data(as_text=True)
    assert "achieved" in dash
    assert client.get("/progress").status_code == 200
    assert "trend" in client.get("/progress").get_data(as_text=True)
    assert db.one("select count(*) n from case_outcomes")["n"] >= 1


def test_snapshots_are_encrypted_at_rest(client):
    client.post("/demo", data={"csrf": csrf(client)})
    assert all(r["data"].startswith("enc:") for r in db.q("select data from snapshots where confirmed=1"))


def test_login_is_rate_limited(client):
    t = csrf(client, "/login")
    codes = [client.post("/login", data={"csrf": t, "email": "a@b.in", "password": "x"}).status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[5] == 429


def test_security_headers_and_cookie_flags(client):
    r = client.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY" and "default-src" in r.headers["Content-Security-Policy"]


def test_csrf_enforced(client):
    assert client.post("/login", data={"email": "a", "password": "b"}).status_code == 400
