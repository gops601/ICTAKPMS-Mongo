from flask import request
from flask_smorest import Blueprint

from app.extensions import IntegrityError, db
from app.models import Batch, BatchMentor, Mentor, Student, User
from app.permissions import current_user, roles_required
from app.permissions.scope import ensure_batch_access, scoped_batches
from app.schemas.org import BatchSchema, BatchUpdateSchema, ProjectDatesSchema, StatusSchema, batch_to_dict, mentor_to_dict
from app.schemas.project import BatchMentorSchema, BatchMentorsSchema, ReassignMentorSchema
from app.services import org_service, project_service, user_service
from app.utils.audit import audit
from app.utils.errors import AppError, NotFound
from app.utils.responses import ok

bp = Blueprint("batches", __name__, url_prefix="/api/batches", description="Batches")
SEC = [{"bearerAuth": []}]
ALL = ("admin", "domain_lead", "mentor", "student")


def _notify_leads(batch):
    from app.services.notification_service import domain_lead_user_ids, domain_mentor_user_ids, notify
    notify(domain_lead_user_ids(batch.domain_id), "batch_assigned", "Batch assigned to your domain",
           f"Batch {batch.code} – {batch.name} was assigned to {batch.domain.name}. "
           "Please check the project start and end dates for this batch.", f"/lead/batches/{batch.id}")
    notify(domain_mentor_user_ids(batch.domain_id), "batch_in_domain", "New batch in your domain",
           f"Batch {batch.code} – {batch.name} was added to {batch.domain.name}. The domain lead will assign mentors to it.", None)


def _sync_domain(batch):
    """A batch in a domain automatically gets that domain's mentors; admins are warned if the domain has no lead."""
    from app.services import domain_sync_service
    domain_sync_service.auto_assign_mentors(batch, current_user())
    domain_sync_service.warn_admins_if_no_lead(batch.domain_id, f"Batch {batch.code}")


def _student_counts(ids):
    if not ids:
        return {}
    return db.session.query(Student).filter(Student.batch_id.in_(ids)).count_by(Student.batch_id)


@bp.get("")
@bp.doc(security=SEC)
@roles_required(*ALL)
def list_batches():
    q = scoped_batches(current_user())
    a = request.args
    if a.get("ou_id", type=int):
        q = q.where(Batch.ou_id == a.get("ou_id", type=int))
    if a.get("domain_id", type=int):
        q = q.where(Batch.domain_id == a.get("domain_id", type=int))
    if a.get("status") in ("active", "closed"):
        q = q.where(Batch.status == a["status"])
    if a.get("kind") in ("project", "internship"):      # batches saved before the field existed are projects
        q = q.where(Batch.kind == "internship") if a["kind"] == "internship" else q.where(Batch.kind != "internship")
    if a.get("q"):
        like = f"%{a['q']}%"
        q = q.where(db.or_(Batch.name.like(like), Batch.code.like(like)))
    sort = {"name": Batch.name, "code": Batch.code, "start_date": Batch.start_date}.get(a.get("sort"), Batch.created_at)
    q = q.order_by(sort.asc() if a.get("order") == "asc" else sort.desc())
    page = db.paginate(q, page=a.get("page", 1, type=int),
                       per_page=min(a.get("per_page", 20, type=int), 100), error_out=False)
    db.session.prefetch(page.items, "ou", "domain", "subdomain")
    counts = _student_counts([b.id for b in page.items])
    return ok([batch_to_dict(b, counts.get(b.id, 0), details=False) for b in page.items],
              meta={"page": page.page, "per_page": page.per_page, "total": page.total, "pages": page.pages})


@bp.post("")
@bp.doc(security=SEC)
@bp.arguments(BatchSchema)
@roles_required("admin", "domain_lead")
def create_batch(data):
    _lead_domain_check(data.get("domain_id"))
    students = data.pop("students", None) or []
    user_service.validate_new_students(students)          # all-or-nothing: nothing is created if any row is invalid
    passwords = user_service.prehash_passwords(len(students))
    batch = org_service.create_batch(data)
    created = user_service.create_students([
        {"batch": batch, "name": s["name"], "email": s["email"], "phone": s.get("phone"),
         "registration_no": s.get("registration_no"), "password": password, "password_hash": password_hash}
        for s, (password, password_hash) in zip(students, passwords)])
    db.session.prefetch([student for student, _ in created], "user", "batch")
    credentials = [user_service.credential_row(student, pw) for student, pw in created]
    audit(current_user().id, "batch.create", "batch", batch.id, {"code": batch.code, "students": len(credentials)})
    _notify_leads(batch)
    _sync_domain(batch)
    db.session.commit()
    return ok({**batch_to_dict(batch, len(credentials)), "credentials": credentials},
              f"Batch created with {len(credentials)} student(s)" if credentials else "Batch created", 201)


@bp.get("/<int:batch_id>")
@bp.doc(security=SEC)
@roles_required(*ALL)
def get_batch(batch_id):
    batch = ensure_batch_access(current_user(), batch_id)
    return ok(batch_to_dict(batch, org_service.batch_student_count(batch.id)))


@bp.put("/<int:batch_id>")
@bp.doc(security=SEC)
@bp.arguments(BatchUpdateSchema)
@roles_required("admin", "domain_lead")
def update_batch(data, batch_id):
    existing = ensure_batch_access(current_user(), batch_id)
    if data.get("domain_id") is not None:
        _lead_domain_check(data["domain_id"])
    old_domain = existing.domain_id
    batch = org_service.update_batch(existing, data)
    audit(current_user().id, "batch.update", "batch", batch.id)
    if batch.domain_id != old_domain:
        _notify_leads(batch)
        _sync_domain(batch)
    if "start_date" in data or "end_date" in data:
        project_service.sync_batch_dates(batch, current_user())   # running projects follow the batch's new window
    db.session.commit()
    return ok(batch_to_dict(batch, org_service.batch_student_count(batch.id)))


@bp.put("/<int:batch_id>/project-dates")
@bp.doc(security=SEC, description="Domain lead, admin or a mentor of the batch sets when projects in this batch start and end.")
@bp.arguments(ProjectDatesSchema)
@roles_required("admin", "domain_lead", "mentor")
def set_project_dates(data, batch_id):
    user = current_user()
    batch = org_service.set_project_dates(ensure_batch_access(user, batch_id), data["project_start_date"],
                                          data["project_end_date"])
    synced = project_service.sync_batch_dates(batch, user)
    audit(user.id, "batch.project_dates", "batch", batch.id, data)
    db.session.commit()
    return ok(batch_to_dict(batch, org_service.batch_student_count(batch.id)), "Project dates saved")


@bp.delete("/<int:batch_id>")
@bp.doc(security=SEC, description="Admin only. Refused (409) while the batch has projects; students must be deleted first "
                                  "or with ?with_students=1 (which also deletes their accounts).")
@roles_required("admin", "domain_lead")
def delete_batch(batch_id):
    user = current_user()
    batch = ensure_batch_access(user, batch_id)
    try:
        info = org_service.delete_batch(batch, user, with_students=request.args.get("with_students") in ("1", "true"))
        audit(user.id, "batch.delete", "batch", batch_id, info)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise AppError("This batch is still referenced by other records. Close it instead.", 409)
    return ok(message=f"Batch {info['code']} was deleted")


@bp.patch("/<int:batch_id>/status")
@bp.doc(security=SEC)
@bp.arguments(StatusSchema)
@roles_required("admin", "domain_lead")
def set_status(data, batch_id):
    batch = org_service.set_batch_status(ensure_batch_access(current_user(), batch_id), data["status"])
    audit(current_user().id, f"batch.{batch.status}", "batch", batch.id)
    db.session.commit()
    return ok(batch_to_dict(batch, org_service.batch_student_count(batch.id)))


def _lead_domain_check(domain_id):
    """A domain lead manages batches only inside the domain(s) they lead (like an admin for those domains)."""
    from app.permissions.scope import lead_domain_ids
    user = current_user()
    if user.role_name == "domain_lead" and domain_id not in lead_domain_ids(user):
        raise NotFound("Domain not found")


# ------------------------------------------------------------ batch mentors
MANAGERS = ("admin", "domain_lead")


def _mentor_or_404(mentor_id):
    m = db.session.get(Mentor, mentor_id)
    if not m:
        raise NotFound("Mentor not found")
    return m


def _batch_mentors(batch):
    links = db.session.query(BatchMentor).filter_by(batch_id=batch.id, is_active=True).all()
    return [mentor_to_dict(l.mentor) for l in links]


@bp.get("/<int:batch_id>/mentors")
@bp.doc(security=SEC)
@roles_required("admin", "domain_lead", "mentor")
def list_batch_mentors(batch_id):
    return ok(_batch_mentors(ensure_batch_access(current_user(), batch_id)))


@bp.post("/<int:batch_id>/mentors")
@bp.doc(security=SEC)
@bp.arguments(BatchMentorSchema)
@roles_required(*MANAGERS)
def assign_mentor(data, batch_id):
    user = current_user()
    batch = ensure_batch_access(user, batch_id)
    project_service.assign_batch_mentor(batch, _mentor_or_404(data["mentor_id"]), user)
    audit(user.id, "batch.mentor_assign", "batch", batch.id, data)
    db.session.commit()
    return ok(_batch_mentors(batch), "Mentor assigned", 201)


@bp.post("/<int:batch_id>/mentors/bulk")
@bp.doc(security=SEC, description="Add several mentors to the batch in one go (all or nothing). Mentors already on the batch are skipped.")
@bp.arguments(BatchMentorsSchema)
@roles_required(*MANAGERS)
def assign_mentors(data, batch_id):
    user = current_user()
    batch = ensure_batch_access(user, batch_id)
    on_batch = {l.mentor_id for l in db.session.query(BatchMentor).filter_by(batch_id=batch.id, is_active=True)}
    added = []
    for mid in dict.fromkeys(data["mentor_ids"]):
        if mid in on_batch:
            continue
        project_service.assign_batch_mentor(batch, _mentor_or_404(mid), user)
        added.append(mid)
    audit(user.id, "batch.mentor_assign_bulk", "batch", batch.id, {"assigned": added})
    db.session.commit()
    return ok(_batch_mentors(batch), f"{len(added)} mentor(s) added", 201)


@bp.post("/<int:batch_id>/mentors/assign-domain")
@bp.doc(security=SEC, description="Assign every active mentor of the batch's domain who is not on the batch yet.")
@roles_required(*MANAGERS)
def assign_domain_mentors(batch_id):
    user = current_user()
    batch = ensure_batch_access(user, batch_id)
    if not batch.domain_id:
        raise AppError("The batch has no domain assigned", 409)
    on_batch = {l.mentor_id for l in db.session.query(BatchMentor).filter_by(batch_id=batch.id, is_active=True)}
    active = db.select(User.id).where(User.is_active.is_(True))
    pool = db.session.query(Mentor).filter(Mentor.domain_id == batch.domain_id, Mentor.user_id.in_(active)).all()
    added = [m for m in pool if m.id not in on_batch]
    for m in added:
        project_service.assign_batch_mentor(batch, m, user)
    audit(user.id, "batch.mentor_assign_domain", "batch", batch.id, {"assigned": [m.id for m in added]})
    db.session.commit()
    return ok(_batch_mentors(batch), f"{len(added)} mentor(s) assigned")


@bp.delete("/<int:batch_id>/mentors/<int:mentor_id>")
@bp.doc(security=SEC)
@roles_required(*MANAGERS)
def remove_mentor(batch_id, mentor_id):
    user = current_user()
    batch = ensure_batch_access(user, batch_id)
    project_service.remove_batch_mentor(batch, _mentor_or_404(mentor_id))
    audit(user.id, "batch.mentor_remove", "batch", batch.id, {"mentor_id": mentor_id})
    db.session.commit()
    return ok(_batch_mentors(batch), "Mentor removed")


@bp.post("/<int:batch_id>/mentors/<int:mentor_id>/reassign")
@bp.doc(security=SEC)
@bp.arguments(ReassignMentorSchema)
@roles_required(*MANAGERS)
def reassign_mentor(data, batch_id, mentor_id):
    user = current_user()
    batch = ensure_batch_access(user, batch_id)
    project_service.reassign_batch_mentor(batch, _mentor_or_404(mentor_id), _mentor_or_404(data["to_mentor_id"]), user)
    audit(user.id, "batch.mentor_reassign", "batch", batch.id, {"from": mentor_id, "to": data["to_mentor_id"]})
    db.session.commit()
    return ok(_batch_mentors(batch), "Mentor reassigned")
