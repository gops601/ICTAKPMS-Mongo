import jwt

from tests.test_srs import world  # noqa: F401

SECRET = "x" * 40


def link(client, world, who="s1"):
    return client.post("/api/code-quality/sso", headers=world["H"][who])


def test_disabled_until_configured(client, world, app):
    app.config.update(CODEQUALITY_URL="", CODEQUALITY_SSO_SECRET="")
    assert client.get("/api/code-quality", headers=world["H"]["s1"]).get_json()["data"]["enabled"] is False
    assert link(client, world).status_code == 503


def test_student_gets_signed_short_lived_link(client, world, app):
    app.config.update(CODEQUALITY_URL="http://portal:5005", CODEQUALITY_SSO_SECRET=SECRET)
    assert client.get("/api/code-quality", headers=world["H"]["s1"]).get_json()["data"]["enabled"] is True
    r = link(client, world)
    assert r.status_code == 200, r.get_json()
    url = r.get_json()["data"]["url"]
    assert url.startswith("http://portal:5005/api/lms/sso-token?token=")
    c = jwt.decode(url.split("token=")[1], SECRET, algorithms=["HS256"])
    assert c["email"] == "s1@x.com" and c["iss"] == "ictak-pms" and c["studentId"] == "S1" and c["batchNo"] == "B1"
    assert 0 < c["exp"] - c["iat"] <= 300


def test_only_students_can_use_it(client, world, app):
    app.config.update(CODEQUALITY_URL="http://portal:5005", CODEQUALITY_SSO_SECRET=SECRET)
    for who in ("m1", "la", "admin"):
        assert link(client, world, who).status_code == 403
