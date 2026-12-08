"""Single sign-on from this portal into the separate Code Quality portal (SonarQube based).

The student clicks a button; we return a link carrying a short-lived HS256 token. The Code Quality portal checks it with the
shared secret, creates the student's account there on first use and signs them in. Nothing is stored here.
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import jwt
from flask import current_app
from flask_smorest import Blueprint

from app.extensions import db
from app.permissions import current_user, login_required, roles_required
from app.permissions.scope import student_profile
from app.utils.audit import audit
from app.utils.errors import AppError
from app.utils.responses import ok

bp = Blueprint("codequality", __name__, url_prefix="/api/code-quality", description="Sign students in to the Code Quality portal")
SEC = [{"bearerAuth": []}]
ISSUER = "ictak-pms"


def _enabled():
    cfg = current_app.config
    return bool(cfg.get("CODEQUALITY_URL") and cfg.get("CODEQUALITY_SSO_SECRET"))


@bp.get("")
@bp.doc(security=SEC, description="Whether the Code Quality portal is connected.")
@login_required
def status():
    return ok({"enabled": _enabled()})


@bp.post("/sso")
@bp.doc(security=SEC, description="A one-time link that opens the Code Quality portal already signed in as this student.")
@roles_required("student")
def sso_link():
    if not _enabled():
        raise AppError("The code quality portal is not connected yet. Please contact your administrator.", 503)
    user, cfg = current_user(), current_app.config
    student = student_profile(user)
    batch = student.batch if student else None
    now = datetime.now(timezone.utc)
    claims = {"iss": ISSUER, "iat": now, "exp": now + timedelta(seconds=cfg["CODEQUALITY_SSO_SECONDS"]),
              "email": user.email.lower(), "name": user.name,
              "studentId": (student.registration_no if student and student.registration_no else f"pms-{user.id}"),
              "batchNo": batch.code if batch else None,
              "domain": batch.domain.name if batch and batch.domain else None}
    token = jwt.encode(claims, cfg["CODEQUALITY_SSO_SECRET"], algorithm="HS256")
    audit(user.id, "code_quality.sso", "user", user.id)
    db.session.commit()
    return ok({"url": f"{cfg['CODEQUALITY_URL']}/api/lms/sso-token?{urlencode({'token': token})}"})
