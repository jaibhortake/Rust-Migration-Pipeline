import { useCallback, useEffect, useRef, useState } from 'react'
import { api, openWs, type Job, type Project } from '../api'
import { Badge, Button, cx, Hint, Icon, Spinner, statusMeta } from '../components/ui'
import type { Theme } from '../hooks'
import Assessment from './Assessment'
import Mappings from './Mappings'
import Migrate from './Migrate'
import Report from './Report'

type Tab = 'assessment' | 'mappings' | 'migrate' | 'report'
const STEPS: { id: Tab; label: string; hint: string; help: string }[] = [
  { id: 'assessment', label: 'Assess', hint: 'what is in the code', help: 'This is a free, instant analysis; no AI has been used yet. It shows how the code is structured, which constructs are risky to move to Rust, and how hard the job is.' },
  { id: 'mappings', label: 'Plan', hint: 'how it maps to Rust', help: 'The migration contract: how each class, library and type becomes Rust. Every file is translated under the same rules. Change anything you disagree with, then save.' },
  { id: 'migrate', label: 'Migrate', hint: 'translate and check', help: 'Modules are translated in dependency order, function by function, and each is compiled before the next. Then the Rust is run against the real original program on generated inputs.' },
  { id: 'report', label: 'Review', hint: 'evidence and code', help: 'What was proven and what was not: test matches, coverage of the original, undefined-behaviour findings, code quality, and the Rust itself.' },
]

export default function ProjectView({ id, tab, theme, go, onError, onChanged }: {
  id: string; tab: string | undefined; theme: Theme; go: (p: string) => void; onError: (e: unknown) => void; onChanged: () => void
}) {
  const [project, setProject] = useState<Project | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [starting, setStarting] = useState(false)
  const ws = useRef<WebSocket | null>(null)
  const active: Tab = (STEPS.some(s => s.id === tab) ? tab : 'assessment') as Tab

  const watch = useCallback((jid: string) => {
    ws.current?.close()
    const w = openWs(jid); ws.current = w
    setJob(j => (j && j.id === jid ? { ...j, events: [] } : { id: jid, project_id: id, status: 'running', events: [], result: null }))
    w.onmessage = m => {
      try {
        const ev = JSON.parse(m.data)
        setJob(j => (j ? { ...j, events: [...j.events, ev] } : j))
      } catch { /* ignore malformed */ }
    }
    w.onclose = async () => {
      if (ws.current !== w) return
      try { const fresh = await api.job(jid); setJob(fresh); onChanged() } catch (e) { onError(e) }
    }
  }, [id, onChanged, onError])

  useEffect(() => {
    let alive = true
    setProject(null); setJob(null)
    api.project(id).then(async p => {
      if (!alive) return
      setProject(p)
      if (p.jobs[0]) {
        const j = await api.job(p.jobs[0].id)
        if (!alive) return
        setJob(j)
        if (j.status === 'running') watch(j.id)
      }
    }).catch(onError)
    return () => { alive = false; ws.current?.close(); ws.current = null }
  }, [id, onError, watch])

  const start = async (resume?: string) => {
    setStarting(true)
    try { const { id: jid } = await api.migrate(id, resume); watch(jid); onChanged(); go(`p/${id}/migrate`) } catch (e) { onError(e) } finally { setStarting(false) }
  }

  if (!project) return (
    <div className="mx-auto max-w-7xl space-y-4 p-6">
      <div className="skeleton h-8 w-64" /><div className="skeleton h-14" />
      <div className="grid grid-cols-3 gap-3"><div className="skeleton h-24" /><div className="skeleton h-24" /><div className="skeleton h-24" /></div>
      <div className="skeleton h-80" />
    </div>
  )

  const status = job?.status ?? 'new'
  const hasReport = !!job?.result?.files
  const idx = STEPS.findIndex(s => s.id === active)
  const reached = (s: Tab) => s === 'assessment' || s === 'mappings' || (s === 'migrate' && true) || (s === 'report' && hasReport)
  const next = STEPS[idx + 1]
  const blocked = project.assessment.summary.blockers.length > 0

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-4 sm:p-6">
      <div className="flex flex-wrap items-center gap-3 animate-fade-in">
        <a href="#/" className="text-sm text-zinc-500 hover:text-zinc-900 dark:hover:text-zinc-100">Projects</a><span className="text-zinc-300">/</span>
        <h1 className="text-xl font-semibold tracking-tight">{project.name}</h1>
        <Badge>{project.language === 'cpp' ? 'C++' : 'Python'}</Badge>
        <Badge tone={statusMeta[status]?.tone}>{status === 'running' && <Spinner className="h-3 w-3" />}{statusMeta[status]?.label}</Badge>
        <Button variant="ghost" size="sm" className="ml-auto" onClick={async () => {
          if (!confirm(`Delete project "${project.name}" and its migrations?`)) return
          try { await api.remove(id); onChanged(); go('') } catch (e) { onError(e) }
        }}>{Icon.trash}Delete</Button>
      </div>

      <nav aria-label="Migration steps" className="rounded-2xl border border-zinc-200 bg-white p-2 shadow-sm dark:border-zinc-800 dark:bg-zinc-900/60">
        <ol className="grid grid-cols-2 gap-1 sm:grid-cols-4">
          {STEPS.map((s, i) => {
            const isActive = s.id === active
            const finished = (s.id === 'migrate' && !!job && status !== 'running') || (s.id === 'report' && hasReport) || i < idx
            const disabled = s.id === 'report' && !hasReport
            return (
              <li key={s.id}>
                <button disabled={disabled} onClick={() => go(`p/${id}/${s.id}`)} aria-current={isActive ? 'step' : undefined}
                  className={cx('flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-all disabled:opacity-40',
                    isActive ? 'bg-brand-50 ring-1 ring-brand-200 dark:bg-brand-500/10 dark:ring-brand-500/30' : 'hover:bg-zinc-50 dark:hover:bg-zinc-800/60')}>
                  <span className={cx('grid h-7 w-7 shrink-0 place-items-center rounded-full text-xs font-semibold transition-colors',
                    isActive ? 'bg-brand-600 text-white' : finished && reached(s.id) ? 'bg-emerald-500 text-white' : 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800')}>
                    {s.id === 'migrate' && status === 'running' ? <Spinner className="h-3.5 w-3.5" /> : finished && !isActive ? Icon.check : i + 1}
                  </span>
                  <span className="min-w-0"><span className="block text-sm font-medium">{s.label}</span><span className="block truncate text-xs text-zinc-500">{s.hint}</span></span>
                </button>
              </li>
            )
          })}
        </ol>
      </nav>

      <Hint title={`Step ${idx + 1} of 4: ${STEPS[idx].label}`}>{STEPS[idx].help}</Hint>

      <div key={active} className="animate-fade-in">
        {active === 'assessment' && <Assessment project={project} theme={theme} />}
        {active === 'mappings' && <Mappings project={project} onError={onError} onSaved={m => setProject(p => (p ? { ...p, mappings: m } : p))} />}
        {active === 'migrate' && <Migrate project={project} job={job} starting={starting} onStart={() => start()} onResume={() => start(job?.id)} onReport={() => go(`p/${id}/report`)} />}
        {active === 'report' && <Report project={project} job={job} theme={theme} />}
      </div>

      {next && next.id !== 'report' && (
        <div className="flex items-center justify-between rounded-xl border border-zinc-200 bg-white p-4 shadow-sm dark:border-zinc-800 dark:bg-zinc-900/60">
          <div className="text-sm text-zinc-600 dark:text-zinc-400">{blocked && active === 'assessment' ? 'Fix the blockers above before migrating.' : <>Next: <b className="text-zinc-900 dark:text-zinc-100">{next.label}</b>, {next.hint}.</>}</div>
          {active === 'mappings' && !blocked ? (
            <Button variant="primary" disabled={status === 'running' || starting} onClick={() => start()}>{starting ? <Spinner /> : Icon.play}Start migration</Button>
          ) : (
            <Button variant="primary" disabled={blocked && active === 'assessment'} onClick={() => go(`p/${id}/${next.id}`)}>{next.label}{Icon.arrow}</Button>
          )}
        </div>
      )}
    </div>
  )
}
