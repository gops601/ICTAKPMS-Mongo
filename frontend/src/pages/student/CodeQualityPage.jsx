import { useEffect, useState } from 'react'
import PageHeader from '../../components/PageHeader'
import CodeQualityButton from '../../components/CodeQualityButton'
import Alert from '../../components/Alert'
import { codeQualityService } from '../../services/adminService'

export default function CodeQualityPage() {
  const [enabled, setEnabled] = useState(null)
  useEffect(() => { codeQualityService.status().then((s) => setEnabled(s.enabled)).catch(() => setEnabled(false)) }, [])
  return (
    <div className="max-w-3xl space-y-4">
      <PageHeader title="Code Quality" subtitle="Analyse your project's GitHub repository for bugs, vulnerabilities and code smells." />
      {enabled === false && <Alert type="info">The Code Quality portal is not connected yet. Please ask your administrator.</Alert>}
      <CodeQualityButton />
    </div>
  )
}
