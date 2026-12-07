from flask import request
from flask_smorest import Blueprint
from marshmallow import EXCLUDE, Schema, fields

from app.extensions import db
from app.models import Batch, Student, StudentProposal, User
from app.permissions import current_user, login_required, roles_required
from app.permissions.scope import lead_domain_ids, mentor_batch_ids, student_profile
from app.services import data_collection, proposal_service
from app.utils.audit import audit
from app.utils.errors import NotFound
from app.utils.files import file_download_response
from app.utils.responses import ok

bp = Blueprint("proposals", __name__, url_prefix="/api/proposals",
               description="Student-proposed problem statements and mentor approval")
SEC = [{"bearerAuth": []}]


class ProposalReviewSchema(Schema):
    class Meta:
        unknown = EXCLUDE
    decision = fields.String(required=True)
    remarks = fields.String(load_default=None, allow_none=True)


def proposal_to_dict(p):
    s = p.student
    return {"id": p.id, "title": p.title, "summary": p.summary, "status": p.status, "remarks": p.remarks,
            "file": {"id": p.file.id, "name": p.file.original_name, "size_bytes": p.file.size_bytes, "url": p.file.external_url},
            "data_collection": p.data_collection or [],
            "datasets": [{"id": d.id, "name": d.file.original_name, "size_bytes": d.file.size_bytes, "url": d.file.external_url,
                          "added_by_staff": d.file.uploaded_by != s.user_id} for d in p.datasets],
            "can_add_dataset": p.status in ("pending", "approved") and not proposal_service.student_submitted_datasets(p),
            "can_add_link": (current_user().role_name == "student" and p.status in ("pending", "approved")
                             and len(p.datasets) < proposal_service.MAX_DATASETS),
            "subdomain": {"id": p.subdomain.id, "name": p.subdomain.name} if p.subdomain else None,
            "shelf": {"id": p.problem_statement.id, "ps_code": p.problem_statement.ps_code} if p.problem_statement else None,
            "is_group": p.is_group, "members": proposal_service.members_view(p),
            "student": {"id": s.id, "name": s.user.name, "registration_no": s.registration_no,
                        "batch": {"id": s.batch.id, "code": s.batch.code, "name": s.batch.name}},
            "submitted_at": p.created_at.isoformat(),
            "reviewed_at": p.reviewed_at.isoformat() if p.reviewed_at else None}


def _scoped(user):
    q = db.select(StudentProposal)
    role = user.role_name
    if role == "admin":
        return q
    if role == "domain_lead":
        batches = db.select(Batch.id).where(Batch.domain_id.in_(lead_domain_ids(user) or {-1}))
        return q.where(StudentProposal.student_id.in_(db.select(Student.id).where(Student.batch_id.in_(batches))))
    if role == "mentor":
        return q.where(StudentProposal.student_id.in_(
            db.select(Student.id).where(Student.batch_id.in_(mentor_batch_ids(user) or {-1}))))
    s = student_profile(user)
    return q.where(StudentProposal.student_id == (s.id if s else -1))


def _get(user, proposal_id):
    p = db.session.scalar(_scoped(user).where(StudentProposal.id == proposal_id))
    if not p:
        raise NotFound("Proposal not found")
    return p


@bp.get("")
@bp.doc(security=SEC)
@login_required
def list_proposals():
    a = request.args
    q = _scoped(current_user())
    if a.get("status"):
        q = q.where(StudentProposal.status == a["status"])
    if a.get("batch_id", type=int):
        q = q.where(StudentProposal.student_id.in_(
            db.select(Student.id).where(Student.batch_id == a.get("batch_id", type=int))))
    if a.get("q"):
        like = f"%{a['q']}%"
        students = db.select(Student.id).where(Student.user_id.in_(db.select(User.id).where(User.name.like(like))))
        q = q.where(db.or_(StudentProposal.title.like(like), StudentProposal.student_id.in_(students)))
    q = q.order_by(StudentProposal.created_at.desc())
    page = db.paginate(q, page=a.get("page", 1, type=int), per_page=min(a.get("per_page", 20, type=int), 100),
                       error_out=False)
    return ok([proposal_to_dict(p) for p in page.items],
              meta={"page": page.page, "per_page": page.per_page, "total": page.total, "pages": page.pages})


@bp.get("/project-template")
@bp.doc(security=SEC, description="The same project template used on the Project Shelf (format=xlsx|csv), as a sample for students.")
@login_required
def project_template():
    import io
    from flask import send_file
    from app.services.templates import build_template
    from app.utils.errors import AppError
    fmt = request.args.get("format", "xlsx")
    if fmt not in ("csv", "xlsx"):
        raise AppError("format must be csv or xlsx", 422)
    content, mime = build_template("problem_statements", None, fmt)
    return send_file(io.BytesIO(content), mimetype=mime, as_attachment=True, download_name=f"project_template.{fmt}")


@bp.get("/data-template")
@bp.doc(security=SEC, description="Excel template for the detailed data-collection sheet (one row per dataset), with an example and instructions.")
@login_required
def data_template():
    from flask import Response
    return Response(data_collection.build_template(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="data-collection-template.xlsx"'})


@bp.post("/parse-template")
@bp.doc(security=SEC, description="multipart/form-data `file`: the filled project template (.xlsx or .csv). Returns the values to put in the proposal page's text boxes; nothing is saved.")
@roles_required("student")
def parse_template():
    from app.services import proposal_pdf
    from app.utils.errors import AppError
    f = request.files.get("file")
    if not f:
        raise AppError("Choose the filled project template (.xlsx or .csv)", 422)
    return ok(proposal_pdf.parse_template(f.filename, f.read()))


def _pdf_response(data, name):
    import io
    from flask import send_file
    safe = "".join(c if c.isalnum() or c in "-_ " else "_" for c in name).strip().replace(" ", "_")[:60] or "proposal"
    return send_file(io.BytesIO(data), mimetype="application/pdf", as_attachment=True, download_name=f"{safe}.pdf")


@bp.post("/pdf")
@bp.doc(security=SEC, description="JSON {title, difficulty, estimated_duration, <rich fields>}: the text typed on the proposal page, returned as a formatted PDF.")
@roles_required("student")
def draft_pdf():
    from app.services import proposal_pdf
    raw = request.get_json(silent=True) or {}
    title = (raw.get("title") or "").strip()[:255]
    details = proposal_service.clean_details(raw)
    student = student_profile(current_user())
    meta = [("Student", current_user().name), ("Batch", f"{student.batch.code} - {student.batch.name}" if student else None),
            ("Status", "Draft")]
    return _pdf_response(proposal_pdf.proposal_pdf(title, details["difficulty"], details["estimated_duration"], details["fields"], meta),
                         title or "proposal")


@bp.get("/<int:proposal_id>/pdf")
@bp.doc(security=SEC, description="A submitted proposal as a formatted PDF (the student, or staff who can see it).")
@login_required
def proposal_pdf_download(proposal_id):
    from app.services import problem_service, proposal_pdf
    p = _get(current_user(), proposal_id)
    ps = p.problem_statement
    fields = {k: getattr(ps, k, None) or "" for k in problem_service.RICH_FIELDS} if ps else {"description": f"<p>{p.summary or ''}</p>" if p.summary else ""}
    meta = [("Student", p.student.user.name), ("Reg. no", p.student.registration_no),
            ("Batch", f"{p.student.batch.code} - {p.student.batch.name}"), ("Status", p.status.title()),
            ("Shelf ID", ps.ps_code if ps else None), ("Submitted", p.created_at.strftime("%d %b %Y"))]
    if p.is_group:
        meta.append(("Group", ", ".join(m["name"] for m in proposal_service.members_view(p))))
    data = proposal_pdf.proposal_pdf(p.title, ps.difficulty if ps else "medium", ps.estimated_duration if ps else None, fields, meta)
    return _pdf_response(data, p.title)


@bp.get("/mine")
@bp.doc(security=SEC, description="The student's own proposals plus whether uploading is currently allowed.")
@roles_required("student")
def my_proposals():
    student = student_profile(current_user())
    if not student:
        raise NotFound("Student profile not found")
    rows = (db.session.query(StudentProposal).filter_by(student_id=student.id)
            .order_by(StudentProposal.created_at.desc()).all())
    reason = proposal_service.upload_block_reason(student)
    domain = student.batch.domain
    return ok({"proposals": [proposal_to_dict(p) for p in rows], "can_upload": reason is None,
               "domain": {"id": domain.id, "name": domain.name} if domain else None,
               "subdomains": [{"id": s.id, "name": s.name} for s in (domain.subdomains if domain else []) if s.is_active],
               "blocked_reason": reason, "has_project": proposal_service.has_project(student)})


@bp.post("")
@bp.doc(security=SEC, description="multipart/form-data: title, summary, subdomain_id (when the domain has subdomains), file (detailed "
                                  "document) or `url` (a link to it), and up to 10 datasets as `datasets` files and/or `dataset_links`. When datasets are attached, `data_sheet` (the filled Excel data-collection template) is required. Approval puts it on the Project Shelf.")
@roles_required("student")
def submit_proposal():
    user = current_user()
    student = student_profile(user)
    if not student:
        raise NotFound("Student profile not found")
    p = proposal_service.submit(student, request.form.get("title"), request.form.get("summary"),
                                request.files.get("file"), user, request.files.getlist("datasets"),
                                request.form.get("subdomain_id", type=int), request.files.get("data_sheet"),
                                request.form.get("project_mode") or "individual", _parse_members(request.form.get("members")),
                                url=request.form.get("url"), dataset_links=request.form.getlist("dataset_links"),
                                details=_parse_json(request.form.get("details"), dict, "details"))
    audit(user.id, "proposal.submit", "student_proposal", p.id)
    db.session.commit()
    return ok(proposal_to_dict(p), "Problem statement submitted for mentor approval", 201)


def _parse_json(raw, kind, name):
    import json
    from app.utils.errors import AppError
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, kind):
        raise AppError(f"{name} is invalid", 422, {name: "Invalid"})
    return data


def _parse_members(raw):
    import json
    from app.utils.errors import AppError
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        raise AppError("members must be a JSON list", 422, {"members": "Invalid members"})
    if not isinstance(data, list):
        raise AppError("members must be a JSON list", 422, {"members": "Invalid members"})
    return data


@bp.get("/classmates")
@bp.doc(security=SEC, description="Batch-mates the student can still add to a group project (no project, no proposal, not in another group).")
@roles_required("student")
def classmates():
    student = student_profile(current_user())
    if not student:
        raise NotFound("Student profile not found")
    return ok({"me": student.id, "max_group_size": proposal_service.MAX_GROUP_SIZE,
               "students": [{"id": s.id, "name": s.user.name, "registration_no": s.registration_no}
                            for s in proposal_service.free_classmates(student)]})


@bp.post("/<int:proposal_id>/review")
@bp.doc(security=SEC, description="decision: approve | reject (remarks required when rejecting). Mentors of the batch, the domain lead and admins.")
@bp.arguments(ProposalReviewSchema)
@roles_required("mentor", "domain_lead", "admin")
def review_proposal(data, proposal_id):
    user = current_user()
    p = proposal_service.review(_get(user, proposal_id), data["decision"], data["remarks"], user)
    audit(user.id, f"proposal.{p.status}", "student_proposal", p.id)
    db.session.commit()
    return ok(proposal_to_dict(p))


@bp.post("/shelf/<int:ps_id>/review")
@bp.doc(security=SEC, description="Approve / reject a student's project straight from the Project Shelf entry.")
@bp.arguments(ProposalReviewSchema)
@roles_required("mentor", "domain_lead", "admin")
def review_from_shelf(data, ps_id):
    user = current_user()
    proposal = db.session.scalar(_scoped(user).where(StudentProposal.problem_statement_id == ps_id))
    if not proposal:
        raise NotFound("Student project not found")
    p = proposal_service.review(proposal, data["decision"], data["remarks"], user)
    audit(user.id, f"proposal.{p.status}", "student_proposal", p.id)
    db.session.commit()
    return ok(proposal_to_dict(p))


@bp.post("/<int:proposal_id>/datasets")
@bp.doc(security=SEC, description="multipart/form-data: file or url (a link), description (optional). Lets the batch's mentors, the domain "
                                  "lead and admins add a dataset when the student did not submit one. A student can add a dataset "
                                  "link (`url`) to their own proposal at any time while it is pending or approved.")
@roles_required("student", "mentor", "domain_lead", "admin")
def add_proposal_dataset(proposal_id):
    user = current_user()
    p = _get(user, proposal_id)
    if user.role_name == "student":
        proposal_service.add_link_by_student(p, request.form.get("url"), request.form.get("description"), user)
    else:
        proposal_service.add_dataset_by_staff(p, request.files.get("file"), request.form.get("url"),
                                              request.form.get("description"), user)
    audit(user.id, "proposal.dataset_add", "student_proposal", p.id)
    db.session.commit()
    return ok(proposal_to_dict(p), "Dataset added", 201)


@bp.get("/<int:proposal_id>/datasets/<int:dataset_id>/download")
@bp.doc(security=SEC)
@login_required
def download_proposal_dataset(proposal_id, dataset_id):
    p = _get(current_user(), proposal_id)
    ds = next((d for d in p.datasets if d.id == dataset_id), None)
    if not ds:
        raise NotFound("Dataset not found")
    return file_download_response(ds.file)


@bp.get("/<int:proposal_id>/download")
@bp.doc(security=SEC)
@login_required
def download_proposal(proposal_id):
    return file_download_response(_get(current_user(), proposal_id).file)
