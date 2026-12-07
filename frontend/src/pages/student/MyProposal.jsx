import { useCallback, useEffect, useRef, useState } from 'react'
import { Download, ExternalLink, FileText, FileUp, Upload } from 'lucide-react'
import { proposalService } from '../../services/adminService'
import { errorMessage, fieldErrors } from '../../services/api'
import PageHeader from '../../components/PageHeader'
import StatusBadge from '../../components/StatusBadge'
import Alert from '../../components/Alert'
import Spinner from '../../components/Spinner'
import DataCollectionTable from '../../components/DataCollectionTable'
import TeamPicker from '../../components/TeamPicker'
import SourceToggle from '../../components/SourceToggle'
import RichTextEditor from '../../components/RichTextEditor'

// The same fields the Project Shelf form uses, typed straight into the page.
const RICH = [
  ['description', 'Project description'], ['problem_definition', 'Problem definition'],
  ['objectives', 'Project objectives'], ['scope', 'Scope'], ['expected_outcomes', 'Expected outcomes'],
  ['functional_requirements', 'Functional requirements'], ['non_functional_requirements', 'Non-functional requirements'],
  ['suggested_technologies', 'Suggested technologies'], ['dataset_info', 'Dataset information'], ['required_skills', 'Required skills'],
]
const EMPTY_DETAILS = { difficulty: 'medium', estimated_duration: '', ...Object.fromEntries(RICH.map(([k]) => [k, ''])) }
const stripTags = (html) => (html || '').replace(/<[^>]*>/g, '').replace(/&nbsp;/g, ' ').trim()

/** A failed blob request carries its JSON error as a Blob; read the message out of it. */
async function blobError(err) {
  try {
    const body = JSON.parse(await err.response.data.text())
    return errorMessage({ response: { data: body } }, 'Download failed')
  } catch { return errorMessage(err, 'Download failed') }
}

const TONE = { pending: 'orange', approved: 'green', rejected: 'red', withdrawn: 'grey' }

/** Lets the student attach one more dataset link to a project they already submitted. */
function AddDatasetLink({ proposal, onAdded, onError }) {
  const [url, setUrl] = useState('')
  const [busy, setBusy] = useState(false)
  const add = async () => {
    if (!url.trim()) return onError('Paste the dataset link first.')
    setBusy(true); onError('')
    try { await proposalService.addDataset(proposal.id, url.trim()); setUrl(''); await onAdded() }
    catch (e) { onError(errorMessage(e)) } finally { setBusy(false) }
  }
  return (
    <div className="mt-2 flex flex-wrap gap-2">
      <input type="url" className="input !w-72" placeholder="Add a dataset link https://…" aria-label={`Dataset link for ${proposal.title}`} value={url} onChange={(e) => setUrl(e.target.value)} />
      <button type="button" className="btn-secondary" onClick={add} disabled={busy}>{busy ? 'Adding…' : 'Add link'}</button>
    </div>
  )
}

/** Students propose their own detailed problem statement; a mentor must approve it. Locked once a project is allocated. */
export default function MyProposal() {
  const fileRef = useRef(null)
  const [info, setInfo] = useState(null)
  const [form, setForm] = useState({ title: '', summary: '' })
  const [file, setFile] = useState(null)
  const [details, setDetails] = useState(EMPTY_DETAILS)
  const [resetKey, setResetKey] = useState(0)
  const [datasets, setDatasets] = useState([])
  const [docMode, setDocMode] = useState('file')
  const [docLink, setDocLink] = useState('')
  const [datasetLinks, setDatasetLinks] = useState('')     // one per line
  const [subdomainId, setSubdomainId] = useState('')
  const dsRef = useRef(null)
  const sheetRef = useRef(null)
  const [sheet, setSheet] = useState(null)
  const [notice, setNotice] = useState('')
  const tplRef = useRef(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [errs, setErrs] = useState({})
  const [done, setDone] = useState(false)
  const [mode, setMode] = useState('individual')          // individual | group
  const [mates, setMates] = useState(null)               // { me, max_group_size, students } once Group is chosen
  const [myRole, setMyRole] = useState('')
  const [team, setTeam] = useState([])

  const load = useCallback(() => proposalService.mine().then(setInfo).catch((e) => setError(errorMessage(e))), [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (mode === 'group' && mates === null) proposalService.classmates().then(setMates).catch((e) => { setError(errorMessage(e)); setMates({ me: null, max_group_size: 6, students: [] }) })
  }, [mode, mates])

  const links = datasetLinks.split('\n').map((x) => x.trim()).filter(Boolean)
  const hasDatasets = datasets.length > 0 || links.length > 0

  const submit = async (e) => {
    e.preventDefault()
    const document_ = docMode === 'link' ? docLink.trim() : file
    const typed = RICH.some(([k]) => stripTags(details[k]))
    if (!document_ && !stripTags(details.description)) return setError('Type the project description, or attach a document or link.')
    const allDatasets = [...datasets, ...links]
    if (allDatasets.length > 10) return setError('At most 10 datasets (files and links together).')
    if (allDatasets.length && !sheet) return setError('Upload the filled data collection sheet (Excel) that describes your datasets.')
    if (mode === 'group' && team.length === 0) return setError('Select the students who are in your group.')
    setBusy(true); setError(''); setErrs({}); setDone(false)
    try {
      const members = mates?.me ? [{ student_id: mates.me, role: myRole }, ...team] : team
      const body = typed ? { ...details, ...Object.fromEntries(RICH.map(([k]) => [k, stripTags(details[k]) ? details[k] : ''])) } : null
      await proposalService.submit(form.title, form.summary, document_ || null, allDatasets, subdomainId || null, sheet, mode, members, body)
      setDetails(EMPTY_DETAILS); setResetKey((n) => n + 1)
      setDocLink(''); setDatasetLinks('')
      setMode('individual'); setMates(null); setTeam([]); setMyRole('')
      setForm({ title: '', summary: '' }); setFile(null); setDatasets([]); setSheet(null); setSubdomainId(''); setDone(true)
      if (sheetRef.current) sheetRef.current.value = ''
      if (fileRef.current) fileRef.current.value = ''
      if (dsRef.current) dsRef.current.value = ''
      await load()
    } catch (err) { setError(errorMessage(err)); setErrs(fieldErrors(err)) } finally { setBusy(false) }
  }
  // The filled project template (Excel/CSV) is read on the server and its content is put in the boxes below.
  const loadTemplate = async (e) => {
    const f = e.target.files?.[0]
    if (!f) return
    setError(''); setNotice(''); setErrs({})
    try {
      const r = await proposalService.parseTemplate(f)
      if (r.values.title) setForm((cur) => ({ ...cur, title: r.values.title }))
      setDetails((cur) => ({ ...cur, difficulty: r.values.difficulty, estimated_duration: r.values.estimated_duration, ...Object.fromEntries(RICH.map(([k]) => [k, r.values[k] || ''])) }))
      setResetKey((n) => n + 1)
      setNotice(`Filled from ${f.name}: ${r.filled.join(', ') || 'nothing found'}. Review the text below, edit anything, then submit.`)
    } catch (err) { setError(errorMessage(err, 'Could not read the template')) }
    if (tplRef.current) tplRef.current.value = ''
  }
  const draftPdf = async () => {
    setError('')
    try { await proposalService.draftPdf({ title: form.title, ...details }) } catch (err) { setError(await blobError(err)) }
  }
  const pdf = async (p) => { try { await proposalService.pdf(p) } catch (err) { setError(await blobError(err)) } }
  const download = async (p) => { try { await proposalService.download(p) } catch (e) { setError(errorMessage(e, 'Download failed')) } }

  if (!info) return error ? <Alert>{error}</Alert> : <Spinner />
  const locked = !info.can_upload

  return (
    <div className="max-w-3xl space-y-4">
      <PageHeader title="My Project Proposal" subtitle="Add your project details and datasets. You can run more than one project: submit as many as the limit allows, and add dataset links later. They go onto the Project Shelf straight away; once your mentor approves, your project starts and you can submit the SRS." />
      <Alert>{error}</Alert>
      {notice && <Alert type="success">{notice}</Alert>}
      {done && <Alert type="success">Added to the Project Shelf. Your mentor has been notified; the SRS opens once they approve it.</Alert>}
      {locked && <Alert type={info.has_project ? 'warning' : 'info'}>{info.blocked_reason}</Alert>}

      <div className="card flex flex-wrap items-center justify-between gap-3" aria-label="Sample project template">
        <div className="min-w-0 text-sm">
          <div className="font-medium text-slate-900">Sample project template</div>
          <p className="text-xs text-slate-500">The same template the Project Shelf uses: title, description, problem definition, objectives, scope, outcomes, requirements, technologies and more. Use it to plan your proposal.</p>
        </div>
        <div className="flex gap-2">
          <button type="button" className="btn-secondary" onClick={() => proposalService.projectTemplate('xlsx').catch((e) => setError(errorMessage(e, 'Download failed')))}><Download className="h-4 w-4" />Excel</button>
          <label className={`btn-secondary cursor-pointer ${locked ? 'pointer-events-none opacity-50' : ''}`} htmlFor="pp-tpl"><FileUp className="h-4 w-4" />Upload filled template</label>
          <input id="pp-tpl" ref={tplRef} type="file" accept=".xlsx,.csv" className="sr-only" aria-label="Upload filled project template" disabled={locked} onChange={loadTemplate} />
          <button type="button" className="btn-secondary" onClick={() => proposalService.projectTemplate('csv').catch((e) => setError(errorMessage(e, 'Download failed')))}><Download className="h-4 w-4" />CSV</button>
        </div>
      </div>

      <form onSubmit={submit} className="card space-y-3" aria-label="Upload project proposal">
        <fieldset disabled={locked || busy} className="space-y-3 disabled:opacity-60">
          <fieldset className="rounded-lg border border-slate-200 p-3">
            <legend className="label !mb-0 px-1">Project type</legend>
            <div className="flex flex-wrap gap-5 text-sm">
              <label className="flex items-center gap-2"><input type="radio" name="pp-mode" checked={mode === 'individual'} onChange={() => setMode('individual')} />Individual project</label>
              <label className="flex items-center gap-2"><input type="radio" name="pp-mode" checked={mode === 'group'} onChange={() => setMode('group')} />Group project</label>
            </div>
            {mode === 'group' && (
              <div className="mt-3 space-y-3">
                {mates === null ? <p className="text-sm text-slate-500">Loading your batch mates…</p> : (
                  <>
                    <div>
                      <label htmlFor="pp-myrole" className="label">Your role in the group</label>
                      <input id="pp-myrole" className="input !w-60" placeholder="Team Lead" maxLength={60} value={myRole} onChange={(e) => setMyRole(e.target.value)} />
                    </div>
                    <div>
                      <div className="label">Select your team mates and give each a role <span className="font-normal text-slate-500">({team.length + 1} of up to {mates.max_group_size} students, including you)</span></div>
                      <TeamPicker students={mates.students} members={team} onChange={setTeam} max={mates.max_group_size - 1} idPrefix="pp" />
                      {errs.members && <p className="mt-1 text-xs text-red-600">{Array.isArray(errs.members) ? errs.members.join('; ') : errs.members}</p>}
                    </div>
                    <p className="text-xs text-slate-500">Once submitted, the group can only be changed by your mentor or Domain Lead.</p>
                  </>
                )}
              </div>
            )}
          </fieldset>
          <div><label htmlFor="pp-title" className="label">Title *</label>
            <input id="pp-title" className="input" required maxLength={255} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
            {errs.title && <p className="mt-1 text-xs text-red-600">{errs.title}</p>}</div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div><label htmlFor="pp-diff" className="label">Difficulty level</label>
              <select id="pp-diff" className="input" value={details.difficulty} onChange={(e) => setDetails({ ...details, difficulty: e.target.value })}>
                <option value="easy">Easy</option><option value="medium">Medium</option><option value="hard">Hard</option>
              </select></div>
            <div><label htmlFor="pp-dur" className="label">Estimated duration</label>
              <input id="pp-dur" className="input" maxLength={60} placeholder="e.g. 4 weeks" value={details.estimated_duration} onChange={(e) => setDetails({ ...details, estimated_duration: e.target.value })} /></div>
          </div>
          {RICH.map(([k, label]) => (
            <RichTextEditor key={`${k}-${resetKey}`} id={`pp-rt-${k}`} label={k === 'description' ? `${label} *` : label} value={details[k]}
              onChange={(html) => setDetails((d) => ({ ...d, [k]: html }))} error={errs[k]} />
          ))}
          {info.domain && (
            <div><label htmlFor="pp-sub" className="label">Subdomain{info.subdomains.length ? ' *' : ''} <span className="font-normal text-slate-500">· {info.domain.name}</span></label>
              <select id="pp-sub" className="input" required={info.subdomains.length > 0} disabled={info.subdomains.length === 0} value={subdomainId} onChange={(e) => setSubdomainId(e.target.value)}>
                <option value="">{info.subdomains.length ? 'Select subdomain…' : 'No subdomains in this domain'}</option>
                {info.subdomains.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
              {errs.subdomain_id && <p className="mt-1 text-xs text-red-600">{errs.subdomain_id}</p>}</div>
          )}
          <div className="space-y-2">
            <SourceToggle name="pp-source" label="How to provide the document" mode={docMode} onChange={(value) => { setDocMode(value); setFile(null); setError('') }} />
            {docMode === 'file' ? (
              <div><label htmlFor="pp-file" className="label">Detailed project proposal <span className="font-normal text-slate-500">(optional if you typed the details above)</span></label>
                <input id="pp-file" ref={fileRef} type="file" className="text-sm" onChange={(e) => setFile(e.target.files?.[0] || null)} />
                <p className="mt-1 text-xs text-slate-500">PDF, Word, PowerPoint, Excel, images or text · up to 25 MB.</p></div>
            ) : (
              <div><label htmlFor="pp-link" className="label">Link to the detailed project proposal <span className="font-normal text-slate-500">(optional if you typed the details above)</span></label>
                <input id="pp-link" type="url" className="input" placeholder="https://drive.google.com/…" value={docLink} onChange={(e) => setDocLink(e.target.value)} />
                <p className="mt-1 text-xs text-slate-500">Share it so that your mentor and domain lead can open it.</p></div>
            )}
            {errs.url && <p className="text-xs text-red-600">{errs.url}</p>}
          </div>
          <div><label htmlFor="pp-ds" className="label">Datasets <span className="font-normal text-slate-500">(optional, up to 10 files and links)</span></label>
            <input id="pp-ds" ref={dsRef} type="file" multiple className="text-sm" onChange={(e) => setDatasets([...(e.target.files || [])])} />
            <p className="mt-1 text-xs text-slate-500">CSV, XLSX, JSON, XML, TXT, ZIP, Parquet · up to 50 MB each. Once a mentor approves, your project and datasets are loaded onto the Project Shelf.</p>
            {errs.datasets && <p className="mt-1 text-xs text-red-600">{errs.datasets}</p>}
            <label htmlFor="pp-ds-links" className="label mt-2">Dataset links <span className="font-normal text-slate-500">(optional, one per line)</span></label>
            <textarea id="pp-ds-links" className="input min-h-[60px]" placeholder="https://www.kaggle.com/datasets/…" value={datasetLinks} onChange={(e) => setDatasetLinks(e.target.value)} />
            {errs.dataset_links && <p className="mt-1 text-xs text-red-600">{errs.dataset_links}</p>}</div>
          <div className="rounded-lg border border-amber-200 bg-amber-50/60 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label htmlFor="pp-sheet" className="label !mb-0">Data collection sheet (Excel){hasDatasets ? ' *' : ''}</label>
              <button type="button" className="btn-secondary" onClick={() => proposalService.dataTemplate().catch((e) => setError(errorMessage(e, 'Download failed')))}><Download className="h-4 w-4" />Download Excel template</button>
            </div>
            <input id="pp-sheet" ref={sheetRef} type="file" accept=".xlsx" className="mt-2 text-sm" onChange={(e) => setSheet(e.target.files?.[0] || null)} />
            <p className="mt-1 text-xs text-slate-500">Describe each dataset (source, type, size, columns, collection method, licence, privacy…). Download the template, fill one row per dataset, and upload it here as .xlsx. Required when you add datasets.</p>
            {errs.data_sheet && <p className="mt-1 text-xs text-red-600">{errs.data_sheet}</p>}
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            <button type="button" className="btn-secondary" onClick={draftPdf} disabled={!form.title.trim() && !RICH.some(([k]) => stripTags(details[k]))}><FileText className="h-4 w-4" />Download as PDF</button>
            <button className="btn-primary" disabled={locked || busy}><Upload className="h-4 w-4" />{busy ? 'Submitting…' : 'Submit for approval'}</button>
          </div>
        </fieldset>
      </form>

      <section className="card" aria-label="Submission history">
        <h3 className="mb-2 font-semibold text-slate-900">My submissions</h3>
        {info.proposals.length === 0 && <p className="text-sm text-slate-500">You have not submitted anything yet.</p>}
        <ul className="divide-y divide-slate-100">
          {info.proposals.map((p) => (
            <li key={p.id} className="flex items-start justify-between gap-3 py-3 text-sm">
              <div className="min-w-0">
                <div className="flex items-center gap-2"><span className="font-medium">{p.title}</span><StatusBadge tone={TONE[p.status]}>{p.status}</StatusBadge>{p.is_group && <StatusBadge tone="blue">Group</StatusBadge>}</div>
                {p.members?.length > 0 && <div className="mt-0.5 text-xs text-slate-600" aria-label="Group members">{p.members.map((m) => `${m.name}${m.role ? ` (${m.role})` : ''}`).join(', ')}</div>}
                <div className="text-xs text-slate-500">{p.file.name}{p.datasets.length ? ` · ${p.datasets.length} dataset(s)` : ''}{p.subdomain ? ` · ${p.subdomain.name}` : ''} · {new Date(p.submitted_at + 'Z').toLocaleDateString()}</div>
                {p.data_collection?.length > 0 && <div className="mt-1 text-xs text-slate-600">Data collection: {p.data_collection.map((r) => r.name).join(', ')}</div>}
                {p.shelf && <div className="mt-1 text-xs font-medium text-green-700">On the Project Shelf as {p.shelf.ps_code}</div>}
                {p.remarks && <div className="mt-1 text-slate-700"><span className="font-medium">Mentor remarks:</span> {p.remarks}</div>}
                {p.datasets.length > 0 && (
                  <ul className="mt-1 space-y-0.5 text-xs" aria-label={`Datasets of ${p.title}`}>
                    {p.datasets.map((ds) => (
                      <li key={ds.id}><button type="button" className="text-brand underline" onClick={() => proposalService.downloadDataset(p, ds).catch((e) => setError(errorMessage(e, 'Download failed')))}>{ds.name}</button>{ds.url ? ' (link)' : ''}</li>
                    ))}
                  </ul>
                )}
                {p.can_add_link && <AddDatasetLink proposal={p} onAdded={load} onError={setError} />}
              </div>
              <div className="flex shrink-0 gap-2">
              <button className="btn-secondary" onClick={() => pdf(p)} aria-label={`Download ${p.title} as PDF`} title="Download as PDF"><FileText className="h-4 w-4" /></button>
              <button className="btn-secondary shrink-0" onClick={() => download(p)} aria-label={`${p.file.url ? 'Open' : 'Download'} ${p.file.name}`}>{p.file.url ? <ExternalLink className="h-4 w-4" /> : <Download className="h-4 w-4" />}</button>
              </div>
            </li>
          ))}
        </ul>
      </section>
    </div>
  )
}
