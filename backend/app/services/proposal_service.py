"""Student-proposed projects.

Flow: the student's problem details go onto the Project Shelf immediately (marked *pending*). A mentor of the batch
approves or rejects. Approval makes the shelf entry allocatable and starts the student's project with that mentor, which
is what unlocks SRS submission. Rejection marks the entry rejected and inactive.
"""
from html import escape

from app.extensions import db
from app.models import (Student, User, BatchMentor, Mentor, ProblemStatement, ProblemStatementDataset, ProblemStatementDocument,
                        ProjectStudent, ProposalDataset, StudentProposal, Subdomain)
from app.models.base import utcnow
from app.services import data_collection, file_service, problem_service
from app.services.notification_service import domain_lead_user_ids, notify
from app.utils.errors import AppError

DECISIONS = {"approve": "approved", "reject": "rejected"}
MAX_DATASETS = 10
MAX_PROJECTS_PER_STUDENT = 5     # projects plus pending proposals a student may have at the same time
MAX_GROUP_SIZE = 6
MAX_ROLE_LEN = 60
LEAD_ROLE = "Team Lead"


def has_project(student):
    return db.session.query(ProjectStudent.id).filter_by(student_id=student.id).first() is not None


def member_block_reason(student):
    """Why this student cannot be put into a group right now (None = free)."""
    if open_project_count(student) >= MAX_PROJECTS_PER_STUDENT:
        return f"{student.user.name} already has the maximum of {MAX_PROJECTS_PER_STUDENT} projects"
    return None


def members_view(p):
    """The group (submitter first) with each student's role; empty for an individual project."""
    if not (p.is_group and p.group_members):
        return []
    ids = [m["student_id"] for m in p.group_members]
    studs = {s.id: s for s in db.session.query(Student).filter(Student.id.in_(ids))}
    return [{"student_id": m["student_id"], "role": m.get("role"), "is_submitter": m["student_id"] == p.student_id,
             "name": studs[m["student_id"]].user.name, "registration_no": studs[m["student_id"]].registration_no}
            for m in p.group_members if m["student_id"] in studs]


def free_classmates(student):
    """Batch-mates who can still be added to a group, for the picker."""
    active = db.select(User.id).where(User.is_active.is_(True))
    mates = (db.session.query(Student)
             .filter(Student.batch_id == student.batch_id, Student.id != student.id, Student.user_id.in_(active))
             .order_by_related(Student.user_id, User.name).all())
    busy = _busy_students(student.batch_id, [m.id for m in mates])
    return db.session.prefetch([m for m in mates if m.id not in busy], "user")


def _pending_group_counts(batch_id):
    """{student_id: n} for pending group proposals that list the student (the submitter is counted separately)."""
    rows = (db.session.query(StudentProposal)
            .filter(StudentProposal.is_group.is_(True), StudentProposal.status == "pending",
                    StudentProposal.student_id.in_(db.select(Student.id).where(Student.batch_id == batch_id))).all())
    counts = {}
    for p in rows:
        for m in p.group_members or []:
            if m.get("student_id") != p.student_id:
                counts[m["student_id"]] = counts.get(m["student_id"], 0) + 1
    return counts


def _busy_students(batch_id, ids):
    """The ids that member_block_reason() would reject, found with a few queries instead of several per student."""
    counts = {}
    for (sid,) in db.session.query(ProjectStudent.student_id).filter(ProjectStudent.student_id.in_(ids)).all():
        counts[sid] = counts.get(sid, 0) + 1
    for (sid,) in db.session.query(StudentProposal.student_id).filter(
            StudentProposal.student_id.in_(ids), StudentProposal.status == "pending").all():
        counts[sid] = counts.get(sid, 0) + 1
    for sid, n in _pending_group_counts(batch_id).items():
        counts[sid] = counts.get(sid, 0) + n
    return {sid for sid in ids if counts.get(sid, 0) >= MAX_PROJECTS_PER_STUDENT}


def clean_group(student, mode, members):
    """Validate the individual/group choice. Returns (is_group, [{"student_id", "role"}, ...]) with the submitter first."""
    if mode in (None, "", "individual"):
        return False, None
    if mode != "group":
        raise AppError("Project type must be individual or group", 422, {"project_mode": "Choose individual or group"})
    roles = {}
    for m in members or []:
        try:
            sid = int(m.get("student_id"))
        except (TypeError, ValueError, AttributeError):
            raise AppError("Each group member needs a student", 422, {"members": "Invalid member"})
        roles[sid] = str(m.get("role") or "").strip()[:MAX_ROLE_LEN]
    mine = roles.pop(student.id, "") or LEAD_ROLE
    if not roles:
        raise AppError("Select at least one other student for a group project", 422, {"members": "Select your team mates"})
    if len(roles) + 1 > MAX_GROUP_SIZE:
        raise AppError(f"A group can have at most {MAX_GROUP_SIZE} students", 422, {"members": "Too many students"})
    found = {s.id: s for s in db.session.query(Student).filter(Student.id.in_(list(roles))).all()}
    problems = []
    for sid in roles:
        s = found.get(sid)
        if s is None or s.batch_id != student.batch_id:
            problems.append(f"Student #{sid} is not in your batch")
        elif (why := member_block_reason(s)):
            problems.append(why)
    if problems:
        raise AppError("Group not possible: " + "; ".join(problems[:4]), 422, {"members": problems})
    return True, [{"student_id": student.id, "role": mine}] + [{"student_id": sid, "role": r} for sid, r in roles.items()]


def open_project_count(student):
    """Projects the student is on (including those from approved proposals) plus their pending proposals, own or group."""
    running = db.session.query(ProjectStudent.id).filter_by(student_id=student.id).count()
    pending = db.session.query(StudentProposal.id).filter(StudentProposal.student_id == student.id,
                                                          StudentProposal.status == "pending").count()
    return running + pending + _pending_group_counts(student.batch_id).get(student.id, 0)


def upload_block_reason(student):
    """Why the student cannot submit another project right now (None = allowed). Drives the disabled state in the UI.

    A student may run several projects; the only limit is MAX_PROJECTS_PER_STUDENT projects/proposals at once."""
    if open_project_count(student) >= MAX_PROJECTS_PER_STUDENT:
        return (f"You already have {MAX_PROJECTS_PER_STUDENT} projects or pending proposals, which is the maximum. "
                "Ask your mentor to reject or close one before adding another.")
    return None


def _clean_subdomain(student, subdomain_id):
    """The project lands in the student's batch domain; pick one of its subdomains when it has any."""
    domain = student.batch.domain
    if not domain:
        raise AppError("Your batch has no domain yet, so a project cannot be uploaded.", 409)
    sub = db.session.get(Subdomain, subdomain_id) if subdomain_id else None
    if subdomain_id and (not sub or sub.domain_id != domain.id or not sub.is_active):
        raise AppError("Choose a subdomain of your batch's domain", 422, {"subdomain_id": "Invalid subdomain"})
    if not sub and any(s.is_active for s in domain.subdomains):
        raise AppError(f"Choose a subdomain of {domain.name}", 422, {"subdomain_id": "Subdomain is required"})
    return sub


def submit(student, title, summary, file_storage, user, dataset_files=None, subdomain_id=None, data_sheet=None,
           project_mode="individual", members=None, url=None, dataset_links=None, details=None):
    title = (title or "").strip()
    if not title:
        raise AppError("Title is required", 422, {"title": "Title is required"})
    if len(title) > 255:
        raise AppError("Title must be at most 255 characters", 422, {"title": "Too long"})
    reason = upload_block_reason(student)
    if reason:
        raise AppError(reason, 409)
    sub = _clean_subdomain(student, subdomain_id)
    is_group, group = clean_group(student, project_mode, members)
    dataset_files = [f for f in (dataset_files or []) if f and f.filename]
    links = [file_service.clean_url(x, "dataset_links") for x in (dataset_links or []) if (x or "").strip()]
    dataset_count = len(dataset_files) + len(links)
    if dataset_count > MAX_DATASETS:
        raise AppError(f"At most {MAX_DATASETS} datasets per project", 422, {"datasets": "Too many files"})
    has_sheet = bool(data_sheet and data_sheet.filename)
    if dataset_count and not has_sheet:
        raise AppError("Describe your datasets in the data collection sheet (download the Excel template) and upload it with them.", 422,
                       {"data_sheet": "Required when you upload datasets"})
    rows = data_collection.parse(data_sheet) if has_sheet else None
    details = clean_details(details)
    has_doc = bool(file_storage and file_storage.filename) or bool((url or "").strip())
    if not has_doc and not details["fields"].get("description"):
        raise AppError("Type the project description, or attach a document or link.", 422, {"description": "Required"})
    if has_doc:
        attachment = file_service.save_source(file_storage, url, "problem_statement", user.id)
    else:                                           # typed project: keep a readable copy as the proposal document
        attachment = file_service.save_upload(_typed_document(title, details), "problem_statement", user.id)
    if not (summary or "").strip() and details["fields"].get("description"):
        summary = _plain(details["fields"]["description"])
    proposal = StudentProposal(data_collection=rows, student_id=student.id, title=title, summary=(summary or "").strip()[:5000] or None,
                               file_id=attachment.id, subdomain_id=sub.id if sub else None,
                               is_group=is_group, group_members=group)
    db.session.add(proposal)
    db.session.flush()
    datasets = []
    for f in dataset_files:
        ds = file_service.save_upload(f, "dataset", user.id)
        db.session.add(ProposalDataset(proposal_id=proposal.id, file_id=ds.id))
        datasets.append(ds)
    for link in links:
        ds = file_service.save_link(link, "dataset", user.id, "dataset_links")
        db.session.add(ProposalDataset(proposal_id=proposal.id, file_id=ds.id))
        datasets.append(ds)
    if has_sheet:                                   # keep the filled sheet itself next to the datasets
        sheet = file_service.save_upload(data_sheet, "dataset", user.id)
        db.session.add(ProposalDataset(proposal_id=proposal.id, file_id=sheet.id, description="Data collection sheet"))
        datasets.append(sheet)
    db.session.flush()
    ps = add_to_shelf(proposal, student, attachment, datasets, user, details)
    on_batch = db.select(BatchMentor.mentor_id).where(BatchMentor.batch_id == student.batch_id,
                                                      BatchMentor.is_active.is_(True))
    mentors = db.session.query(Mentor.user_id).filter(Mentor.id.in_(on_batch)).all()
    notify({m[0] for m in mentors}, "proposal_submitted", "Student project awaiting approval",
           f"{student.user.name} submitted “{title}” ({ps.ps_code}). Approve it so they can start the SRS.",
           "/mentor/proposals")
    if is_group:
        mates = db.session.query(Student).filter(Student.id.in_([m["student_id"] for m in group[1:]])).all()
        notify({s.user_id for s in mates}, "group_proposal", "You were added to a group project",
               f"{student.user.name} proposed “{title}” as a group project with you. It is awaiting mentor approval.", "/student/proposal")
    notify(domain_lead_user_ids(ps.domain_id), "shelf_student_project", "Student project added to the Project Shelf",
           f"“{ps.title}” ({ps.ps_code}) by {student.user.name} is on your shelf, awaiting mentor approval.",
           f"/lead/project-shelf/{ps.id}")
    return proposal


def _plain(html):
    import bleach
    return " ".join(bleach.clean(html or "", tags=[], strip=True).split())[:5000]


def clean_details(raw):
    """Typed project content (same fields as the Project Shelf form). Rich text is sanitised like the shelf does."""
    raw = raw if isinstance(raw, dict) else {}
    fields = {}
    for k in problem_service.RICH_FIELDS:
        v = (raw.get(k) or "").strip()
        if len(v) > problem_service.MAX_TEXT:
            raise AppError(f"{problem_service.FIELD_LABELS[k]} is too long", 422, {k: "Too long"})
        if v:
            fields[k] = problem_service.sanitize_html(v)
    difficulty = raw.get("difficulty") or "medium"
    if difficulty not in problem_service.DIFFICULTIES:
        raise AppError("Invalid difficulty", 422, {"difficulty": "Invalid"})
    return {"fields": fields, "difficulty": difficulty, "estimated_duration": (raw.get("estimated_duration") or "").strip()[:60] or None}


def _typed_document(title, details):
    import io
    from werkzeug.datastructures import FileStorage
    parts = [f"# {title}", ""]
    for k, html in details["fields"].items():
        parts += [f"## {problem_service.FIELD_LABELS[k]}", _plain(html), ""]
    return FileStorage(stream=io.BytesIO("\n".join(parts).encode("utf-8")), filename="project-proposal.md")


def add_to_shelf(proposal, student, document, datasets, user, details=None):
    """The student's problem details go onto the Project Shelf straight away, marked pending until a mentor approves."""
    body = proposal.summary or proposal.title
    typed = (details or {}).get("fields") or {}
    ps = ProblemStatement(**{k: v for k, v in typed.items() if k != "description"},
        estimated_duration=(details or {}).get("estimated_duration"),
        ps_code=problem_service.new_ps_code(), title=proposal.title, domain_id=student.batch.domain_id,
        subdomain_id=proposal.subdomain_id,
        description=typed.get("description") or problem_service.sanitize_html(f"<p>{escape(body)}</p>"),
        difficulty=(details or {}).get("difficulty", "medium"), status="active", approval_status="pending", source_type="internal", created_by=user.id,
        proposed_by_student_id=student.id, data_collection=proposal.data_collection)
    db.session.add(ps)
    db.session.flush()
    db.session.add(ProblemStatementDocument(problem_statement_id=ps.id, file_id=document.id,
                                            description=f"Detailed project document by {student.user.name}"))
    for ds in datasets:
        db.session.add(ProblemStatementDataset(problem_statement_id=ps.id, file_id=ds.id))
    proposal.problem_statement_id = ps.id
    db.session.flush()
    return ps


def student_submitted_datasets(proposal):
    """True when the student themselves attached datasets (or the data sheet) to the proposal."""
    owner = proposal.student.user_id
    return any(d.file.uploaded_by == owner for d in proposal.datasets)


def add_dataset_by_staff(proposal, file_storage, url, description, user):
    """A mentor / domain lead / admin supplies the dataset when the student did not submit one."""
    if proposal.status not in ("pending", "approved"):
        raise AppError(f"A {proposal.status} proposal cannot take a dataset", 409)
    if student_submitted_datasets(proposal):
        raise AppError("The student already submitted datasets for this project", 409)
    if len(proposal.datasets) >= MAX_DATASETS:
        raise AppError(f"At most {MAX_DATASETS} datasets per project", 422, {"datasets": "Too many files"})
    attachment = file_service.save_source(file_storage, url, "dataset", user.id)
    description = (description or "").strip()[:255] or f"Added by {user.name}"
    db.session.add(ProposalDataset(proposal_id=proposal.id, file_id=attachment.id, description=description))
    if proposal.problem_statement_id:               # keep the Project Shelf entry in step
        db.session.add(ProblemStatementDataset(problem_statement_id=proposal.problem_statement_id, file_id=attachment.id,
                                               description=description))
    db.session.flush()
    return attachment


def add_link_by_student(proposal, url, description, user):
    """The submitting student adds a dataset link to their own proposal after submitting it."""
    if proposal.status not in ("pending", "approved"):
        raise AppError(f"A {proposal.status} proposal cannot take a dataset", 409)
    if not (url or "").strip():
        raise AppError("Paste the dataset link", 422, {"url": "A link is required"})
    if len(proposal.datasets) >= MAX_DATASETS:
        raise AppError(f"At most {MAX_DATASETS} datasets per project", 422, {"datasets": "Too many files"})
    attachment = file_service.save_link(file_service.clean_url(url, "url"), "dataset", user.id, "url")
    description = (description or "").strip()[:255] or None
    db.session.add(ProposalDataset(proposal_id=proposal.id, file_id=attachment.id, description=description))
    if proposal.problem_statement_id:               # keep the Project Shelf entry in step
        db.session.add(ProblemStatementDataset(problem_statement_id=proposal.problem_statement_id, file_id=attachment.id,
                                               description=description))
    db.session.flush()
    return attachment


def review(proposal, decision, remarks, user):
    if decision not in DECISIONS:
        raise AppError("decision must be approve or reject", 422)
    if proposal.status != "pending":
        raise AppError(f"This proposal was already {proposal.status}", 409)
    remarks = (remarks or "").strip() or None
    if decision == "reject" and not remarks:
        raise AppError("Remarks are required when rejecting", 422, {"remarks": "Tell the student why"})
    proposal.status, proposal.remarks = DECISIONS[decision], remarks
    proposal.reviewed_by, proposal.reviewed_at = user.id, utcnow()
    ps = proposal.problem_statement
    extra = ""
    if proposal.status == "approved":
        ps.approval_status = "approved"
        project = _start_project(proposal, ps, user)
        extra = f" It is on the Project Shelf as {ps.ps_code} and your project has started and is now in SRS Preparation – submit your SRS and GitHub repository link within the first week."
        notify(domain_lead_user_ids(ps.domain_id), "shelf_student_project", "Student project approved",
               f"“{ps.title}” ({ps.ps_code}) was approved and allocated to {proposal.student.user.name}.",
               f"/projects/{project.id}")
    else:
        ps.approval_status, ps.status = "rejected", "inactive"
    team = [proposal.student.user_id]
    if proposal.is_group and proposal.group_members:
        team = [s.user_id for s in db.session.query(Student).filter(Student.id.in_([m["student_id"] for m in proposal.group_members]))]
    notify(set(team), "proposal_reviewed", f"Project {proposal.status}",
           f"“{proposal.title}” was {proposal.status}." + extra + (f" Remarks: {remarks}" if remarks else ""),
           "/student/project" if proposal.status == "approved" else "/student/proposal")
    return proposal


def _start_project(proposal, ps, mentor_user):
    """Mentor approval = allocation: the student's own problem becomes their project, with the approving mentor."""
    from app.services import project_service  # local import: project_service imports this module
    student = proposal.student
    mentor = db.session.query(Mentor).filter_by(user_id=mentor_user.id).first()
    if mentor and not db.session.query(BatchMentor.id).filter_by(batch_id=student.batch_id, mentor_id=mentor.id, is_active=True).first():
        mentor = None            # an admin / lead who is not on this batch: the batch's own mentors apply
    ids = [m["student_id"] for m in proposal.group_members] if proposal.is_group and proposal.group_members else [student.id]
    projects = project_service.allocate(
        student.batch, [{"problem_statement_id": ps.id, "student_ids": ids, "team": len(ids) > 1}], mentor_user,
        mentor_id=mentor.id if mentor else None, project_type="other", allow_existing=True)   # Academic OU: a student's own idea is "Other"
    project = projects[0]
    if len(ids) > 1:                                  # the roles the group chose, the submitter is the team lead
        roles = {m["student_id"]: m.get("role") or None for m in proposal.group_members}
        for pm in project.members:
            pm.role = roles.get(pm.student_id)
    # approval is the green light: the project moves straight on to SRS Preparation (done as the student, who owns that step)
    from app.services import lifecycle
    lifecycle.transition(project, "srs_preparation", student.user, f"Proposal approved by {mentor_user.name}")
    return project


def withdraw_pending(student_ids):
    """A student who gets a project some other way no longer needs an open proposal (and its pending shelf entry)."""
    pending = db.session.query(StudentProposal).filter(StudentProposal.student_id.in_(student_ids or [-1]),
                                                       StudentProposal.status == "pending").all()
    for p in pending:
        p.status, p.remarks = "withdrawn", "Withdrawn automatically: a project was allocated."
        if p.problem_statement and p.problem_statement.approval_status == "pending":
            p.problem_statement.approval_status, p.problem_statement.status = "withdrawn", "inactive"
