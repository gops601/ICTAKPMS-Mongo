import { useEffect, useState } from 'react'
import { ExternalLink, ShieldCheck } from 'lucide-react'
import { codeQualityService } from '../services/adminService'
import { errorMessage } from '../services/api'
import Alert from './Alert'

/** Opens the Code Quality portal in a new tab, already signed in as the student (single sign-on). Hidden until it is connected. */
export default function CodeQualityButton() {
  const [enabled, setEnabled] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => { codeQualityService.status().then((s) => setEnabled(s.enabled)).catch(() => setEnabled(false)) }, [])

  const open = async () => {
    setError(''); setBusy(true)
    const tab = window.open('', '_blank')           // opened now, so the browser does not treat it as a pop-up
    try {
      const { url } = await codeQualityService.ssoLink()
      if (tab) tab.location.href = url
      else window.location.assign(url)
    } catch (e) { tab?.close(); setError(errorMessage(e)) } finally { setBusy(false) }
  }

  if (!enabled) return null
  return (
    <section className="card space-y-3" aria-label="Code quality">
      <h2 className="flex items-center gap-2 font-semibold text-slate-900"><ShieldCheck className="h-5 w-5" />Code quality check</h2>
      <p className="text-sm text-slate-600">Open the Code Quality portal, signed in automatically, and submit your GitHub link for analysis.</p>
      <Alert>{error}</Alert>
      <button className="btn-primary" onClick={open} disabled={busy}><ExternalLink className="h-4 w-4" />{busy ? 'Opening…' : 'Check code quality'}</button>
    </section>
  )
}
