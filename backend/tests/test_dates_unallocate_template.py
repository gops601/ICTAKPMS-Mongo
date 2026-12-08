"""Unallocate, project/batch date sync, and the Project Shelf upload template (prefill + reference sheet)."""
import io
from datetime import date

from openpyxl import load_workbook

from app.extensions import db
from app.models import Batch, Notification, Project, ProjectReview, ProjectStudent, ProblemStatement, Subdomain

from .test_projects import allocate, assign, world  # noqa: F401  (world is a fixture)


def _project(world, client, idx=(0,), **kw):
    r = allocate(client, world, list(idx), **kw)
    assert r.status_code == 201, r.get_json()
    return r.get_json()["data"][0]["id"]


# ------------------------------------------------------------------ unallocate
def test_unallocate_removes_project_but_keeps_shelf_entry(client, world):
    pid = _project(world, client)
    r = client.post(f"/api/projects/{pid}/unallocate", headers=world["H"]["la"], json={})
    assert r.status_code == 200
    assert db.session.get(Project, pid) is None
    assert db.session.get(ProblemStatement, world["ps"].id) is not None      # still on the shelf
    assert db.session.query(ProjectStudent).filter_by(student_id=world["students"][0].id).count() == 0
    # the student can be allocated again
    assert allocate(client, world, [0]).status_code == 201


def test_unallocate_one_member_of_a_team_keeps_the_project(client, world):
    pid = _project(world, client, idx=(0, 1), team=True)
    sid = world["students"][1].id
    assert client.post(f"/api/projects/{pid}/unallocate", headers=world["H"]["la"], json={"student_id": sid}).status_code == 200
    assert db.session.get(Project, pid) is not None
    assert [m.student_id for m in db.session.get(Project, pid).members] == [world["students"][0].id]


def test_unallocate_only_for_admin_and_lead_and_only_early_stages(client, world):
    pid = _project(world, client)
    assign(client, world, world["m1"])
    assert client.post(f"/api/projects/{pid}/unallocate", headers=world["H"]["m1"], json={}).status_code == 403
    assert client.post(f"/api/projects/{pid}/unallocate", headers=world["H"]["s1"], json={}).status_code == 403
    db.session.get(Project, pid).stage = "implementation"
    db.session.commit()
    assert client.post(f"/api/projects/{pid}/unallocate", headers=world["H"]["admin"], json={}).status_code == 409


# ----------------------------------------------------------- project dates
def test_project_dates_shift_reviews_and_notify(client, world):
    pid = _project(world, client, start_date="2026-12-02")
    reviews = lambda: [r.due_date for r in db.session.query(ProjectReview).filter_by(project_id=pid).order_by(ProjectReview.week_no)]
    before = reviews()
    r = client.patch(f"/api/projects/{pid}/dates", headers=world["H"]["la"],
                     json={"start_date": "2026-12-07", "target_end_date": "2026-12-28"})
    assert r.status_code == 200, r.get_json()
    p = db.session.get(Project, pid)
    assert (p.start_date, p.target_end_date) == (date(2026, 12, 7), date(2026, 12, 28))
    assert [b.toordinal() + 5 for b in before] == [a.toordinal() for a in reviews()]       # every due date moved 5 days
    assert db.session.query(Notification).filter_by(type="project_dates_changed").count() >= 1
    assert r.get_json()["data"]["start_date"] == "2026-12-07"                                 # what students/others read


def test_project_dates_validation_and_roles(client, world):
    pid = _project(world, client, start_date="2026-12-02")
    H = world["H"]
    bad = client.patch(f"/api/projects/{pid}/dates", headers=H["la"], json={"start_date": "2026-12-10", "target_end_date": "2026-12-01"})
    assert bad.status_code == 422
    assert client.patch(f"/api/projects/{pid}/dates", headers=H["s1"], json={"start_date": "2026-12-03"}).status_code == 403
    # a mentor of the batch may change it; one outside it may not
    assign(client, world, world["m1"])
    ok = client.patch(f"/api/projects/{pid}/dates", headers=H["m1"], json={"start_date": "2026-12-03", "target_end_date": "2026-12-30"})
    assert ok.status_code == 200, ok.get_json()
    assert client.patch(f"/api/projects/{pid}/dates", headers=H["m3"], json={"start_date": "2026-12-04"}).status_code in (403, 404)
    db.session.get(Project, pid).stage = "completed"
    db.session.commit()
    assert client.patch(f"/api/projects/{pid}/dates", headers=H["admin"], json={"start_date": "2026-12-05"}).status_code == 409


# -------------------------------------------------------- batch date sync
def test_batch_project_dates_propagate_to_projects(client, world):
    pid = _project(world, client, start_date="2026-12-02")
    r = client.put(f"/api/batches/{world['batch'].id}/project-dates", headers=world["H"]["admin"],
                   json={"project_start_date": "2026-12-07", "project_end_date": "2026-12-28"})
    assert r.status_code == 200, r.get_json()
    p = db.session.get(Project, pid)
    assert (p.start_date, p.target_end_date) == (date(2026, 12, 7), date(2026, 12, 28))
    assert db.session.query(Notification).filter_by(type="project_dates_changed").count() >= 1


def test_mentor_of_batch_can_set_batch_dates_others_cannot(client, world):
    pid = _project(world, client, start_date="2026-12-02")
    assign(client, world, world["m1"])
    body = {"project_start_date": "2026-12-10", "project_end_date": "2026-12-31"}
    assert client.put(f"/api/batches/{world['batch'].id}/project-dates", headers=world["H"]["m1"], json=body).status_code == 200
    assert db.session.get(Project, pid).start_date == date(2026, 12, 10)
    assert client.put(f"/api/batches/{world['batch'].id}/project-dates", headers=world["H"]["m3"], json=body).status_code in (403, 404)
    assert client.put(f"/api/batches/{world['batch'].id}/project-dates", headers=world["H"]["s1"], json=body).status_code == 403


# ------------------------------------------------------------- shelf template
def _sheet(resp, name=None):
    wb = load_workbook(io.BytesIO(resp.data))
    return wb, (wb[name] if name else wb.active)


def test_shelf_template_prefills_domain_and_subdomain_for_a_batch(client, world):
    sub = Subdomain(domain_id=world["batch"].domain_id, name="Computer Vision")
    db.session.add(sub)
    db.session.flush()
    world["batch"].subdomain_id = sub.id
    db.session.commit()
    r = client.get(f"/api/problem-statements/template?format=xlsx&batch_id={world['batch'].id}", headers=world["H"]["la"])
    assert r.status_code == 200
    _, ws = _sheet(r)
    headers = [c.value for c in ws[1]]
    d, s = headers.index("Domain Code"), headers.index("Subdomain")
    for row in (2, 3, 150):
        assert ws.cell(row=row, column=d + 1).value == "AIML"
        assert ws.cell(row=row, column=s + 1).value == "Computer Vision"
    csv = client.get(f"/api/problem-statements/template?format=csv&batch_id={world['batch'].id}", headers=world["H"]["la"])
    assert b"AIML" in csv.data and b"Computer Vision" in csv.data


def test_shelf_template_without_batch_lists_codes_and_subdomain_names(client, world):
    db.session.add(Subdomain(domain_id=world["batch"].domain_id, name="Computer Vision"))
    db.session.commit()
    r = client.get("/api/problem-statements/template?format=xlsx", headers=world["H"]["la"])
    wb, ws = _sheet(r)
    assert "Domains & Subdomains" in wb.sheetnames
    rows = [[c.value for c in row] for row in wb["Domains & Subdomains"].iter_rows(min_row=2)]
    assert ["AIML", rows[[x[0] for x in rows].index("AIML")][1], "Computer Vision"] in rows
    assert ws.cell(row=2, column=[c.value for c in ws[1]].index("Domain Code") + 1).value is None   # nothing prefilled


def test_shelf_template_for_a_batch_the_user_cannot_see_is_refused(client, world):
    r = client.get(f"/api/problem-statements/template?format=xlsx&batch_id={world['batch'].id}", headers=world["H"]["lb"])
    assert r.status_code in (403, 404)
