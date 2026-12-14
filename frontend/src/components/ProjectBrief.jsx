import { useCallback, useEffect, useState } from 'react'
import { psService } from '../services/adminService'
import { errorMessage } from '../services/api'
import AttachmentPanel from './AttachmentPanel'
import DataCollectionTable from './DataCollectionTable'
import Alert from './Alert'
import Spinner from './Spinner'
import { useAuth } from '../context/AuthContext'

const SECTIONS = [
  ['description', 'Project description'], ['problem_definition', 'Problem definition'],
  ['objectives', 'Project objectives'], ['scope', 'Scope'], ['expected_outcomes', 'Expected outcomes'],
  ['functional_requirements', 'Functional requirements'], ['non_functional_requirements', 'Non-functional requirements'],
  ['suggested_technologies', 'Suggested technologies'], ['dataset_info', 'Dataset information'], ['required_skills', 'Required skills'],
]

/** The complete allocated problem statement (all sections, datasets and reference documents), shown inside the project page. */
export default function ProjectBrief({ psId }) {
  const { user } = useAuth()
  const [ps, setPs] = useState(null)
  const [error, setError] = useState('')
  const load = useCallback(() => psService.get(psId).then(setPs).catch((e) => setError(errorMessage(e))), [psId])
  useEffect(() => { load() }, [load])

  if (error) return <Alert>{error}</Alert>
  if (!ps) return <Spinner />
  return (
    <div className="space-y-4" aria-label="Project details">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-slate-500">Project details</h2>
      <div className="card text-sm text-slate-700">
        <span className="font-medium">{ps.title}</span> · {ps.ps_code} · {ps.domain.name}{ps.subdomain ? ` › ${ps.subdomain.name}` : ''}
        {ps.estimated_duration ? ` · ${ps.estimated_duration}` : ''} · <span className="capitalize">{ps.difficulty}</span>
        {ps.source_type === 'industry' && ps.industry ? ` · Industry: ${ps.industry}` : ''}
      </div>
      {SECTIONS.filter(([k]) => ps[k]).map(([k, label]) => (
        <section key={k} className="card" aria-label={label}>
          <h3 className="mb-2 text-sm font-semibold uppercase tracking-wide text-slate-500">{label}</h3>
          {/* HTML is sanitised server-side (bleach allow-list) before storage. */}
          <div className="rich-content text-sm text-slate-800" dangerouslySetInnerHTML={{ __html: ps[k] }} />
        </section>
      ))}
      <DataCollectionTable rows={ps.data_collection} />
      <AttachmentPanel psId={ps.id} kind="datasets" title="Datasets" canEdit canDelete={ps.can_edit} linkOnly={user.role === 'student'} items={ps.datasets} onChanged={load} />
      <AttachmentPanel psId={ps.id} kind="documents" title="Reference documents" canEdit={ps.can_edit} items={ps.documents} onChanged={load} />
    </div>
  )
}
