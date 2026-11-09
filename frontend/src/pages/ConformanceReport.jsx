import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../services/api'
import { errorMessage, GraphResults } from '../components/GraphResults'
import ConformanceResults from '../components/ConformanceResults'

export default function ConformanceReport() {
  const { id } = useParams()
  const [report, setReport] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let active = true
    setLoading(true)
    api.getReport(id).then((data) => { if (active) setReport(data) }).catch((requestError) => { if (active) setError(errorMessage(requestError)) }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [id])

  if (loading) return <div className="text-sm text-slate-400">Loading saved report…</div>
  if (error) return <div className="space-y-4"><h2 className="text-2xl font-bold text-white">Conformance report</h2><p role="alert" className="rounded-xl border border-rose-500/20 bg-rose-500/10 p-4 text-sm text-rose-300">{error}</p><Link className="text-indigo-300 hover:text-indigo-200" to="/analysis">Run an end-to-end analysis →</Link></div>
  if (!report) return null
  const result = { verdict: report.summary?.verdict || report.verdict, violations: report.violations || [], summary: report.summary || {}, report_id: report.id || id, run_id: report.run_id }
  const storedRca = Object.fromEntries((report.rca_results || []).map((item) => [item.violation_id, item.rca || item]))

  return <div className="max-w-6xl space-y-6">
    <div className="flex flex-wrap items-end justify-between gap-3"><div><h2 className="text-2xl font-bold tracking-tight text-white">Conformance Report</h2><p className="mt-1 text-sm text-slate-400">Repository: {report.repository || 'Not recorded'} · Status: {report.status || 'unknown'}</p><p className="mt-1 font-mono text-xs text-slate-500">Report {report.id || id} · Run {report.run_id || '—'} · Created {report.created_at ? new Date(report.created_at).toLocaleString() : '—'}</p></div><Link className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 hover:bg-slate-800" to="/analysis">New end-to-end run</Link></div>
    {(report.intended_graph || report.current_graph) && <div className="grid gap-5 xl:grid-cols-2">{report.intended_graph && <GraphResults title="Intended architecture (diagram)" graph={report.intended_graph}/>}{report.current_graph && <GraphResults title="Recovered architecture (repository)" graph={report.current_graph}/>}</div>}
    <ConformanceResults result={result} rcaResults={storedRca}/>
    {(report.git_evidence?.length > 0 || report.rca_results?.length > 0 || report.evidence_packages?.length > 0) && <details className="rounded-xl border border-slate-800 bg-slate-950/60 p-4"><summary className="cursor-pointer text-sm text-slate-300">Saved RCA and Git evidence ({report.rca_results?.length || 0} RCA results · {report.git_evidence?.length || 0} Git records)</summary><pre className="mt-3 max-h-96 overflow-auto rounded-lg bg-slate-900 p-3 text-xs text-slate-300">{JSON.stringify({ rca_results: report.rca_results, git_evidence: report.git_evidence, evidence_packages: report.evidence_packages }, null, 2)}</pre></details>}
    <details className="rounded-xl border border-slate-800 bg-slate-950/60 p-4"><summary className="cursor-pointer text-sm text-slate-300">Complete saved report JSON</summary><pre className="mt-3 max-h-[32rem] overflow-auto rounded-lg bg-slate-900 p-3 text-xs text-slate-300">{JSON.stringify(report, null, 2)}</pre></details>
  </div>
}

