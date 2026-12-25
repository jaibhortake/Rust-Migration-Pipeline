import { useEffect, useState } from 'react'
import { api, type Plan as P, type Project } from '../api'
import { Badge, Button, Card, Icon, Stat, type Tone } from '../components/ui'

const tone: Record<string, Tone> = { open: 'zinc', translated: 'blue', verified: 'green', blocked: 'red', done: 'green' }

export default function Plan({ project, jobStatus, onError }: { project: Project; jobStatus: string; onError: (e: unknown) => void }) {
  const [p, setP] = useState<P | null>(null)
  useEffect(() => { api.plan(project.id).then(setP).catch(onError) }, [project.id, jobStatus, onError])
  if (!p) return <div className="skeleton h-80" />
  const save = (f: string) => { window.location.href = `/api/projects/${project.id}/plan?format=${f}` }
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Epics" value={p.totals.epics} hint="in dependency order" />
        <Stat label="Stories" value={p.totals.stories} hint="one per module" />
        <Stat label="Tasks" value={p.totals.tasks} hint="one per class or function" />
        <Stat label="By hand" value={`${p.totals.hours}h`} hint="heuristic estimate" />
      </div>
      <div className="flex gap-2"><Button size="sm" onClick={() => save('md')}>{Icon.download}Plan (.md)</Button><Button size="sm" onClick={() => save('csv')}>{Icon.download}For an issue tracker (.csv)</Button></div>
      {p.bugs.length > 0 && (
        <Card title={`Follow-ups found by the last migration (${p.bugs.length})`}>
          <ul className="space-y-2 text-sm">{p.bugs.map((b, i) => <li key={i} className="flex flex-wrap items-baseline gap-2"><Badge tone={b.severity === 'high' ? 'red' : 'amber'}>{b.severity}</Badge><span className="font-medium">{b.title}</span><span className="font-mono text-xs break-all text-zinc-500">{b.detail}</span></li>)}</ul>
        </Card>
      )}
      {p.epics.map(e => (
        <Card key={e.id} title={e.title} action={<><span className="text-xs text-zinc-500">{e.owner} · {e.estimate_hours}h</span><Badge tone={tone[e.status]}>{e.status}</Badge></>}>
          <div className="space-y-2">
            {e.stories.map(s => (
              <details key={s.id} className="rounded-lg border border-zinc-100 p-3 dark:border-zinc-800">
                <summary className="flex cursor-pointer flex-wrap items-center gap-2 text-sm"><span className="font-medium">{s.title}</span><Badge tone={tone[s.status]}>{s.status}</Badge>
                  <span className="ml-auto text-xs text-zinc-500">{s.tasks.filter(t => t.status === 'done').length}/{s.tasks.length} tasks · {s.estimate_hours}h</span></summary>
                <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">{s.description}</p>
                {s.affects.length > 0 && <p className="mt-1 text-xs text-zinc-500">A change here affects: {s.affects.join(', ')}</p>}
                <ul className="mt-2 space-y-1.5 text-sm">{s.tasks.map(t => (
                  <li key={t.id}><span className="flex items-center gap-2"><span className={t.status === 'done' ? 'text-emerald-600' : 'text-zinc-300'}>{Icon.check}</span><span className="font-mono text-xs">{t.title}</span>{t.hazards.map(h => <Badge key={h} tone="amber">{h}</Badge>)}</span>
                    <ul className="ml-6 list-disc pl-4 text-xs text-zinc-500">{t.steps.map(x => <li key={x}>{x}</li>)}</ul></li>
                ))}</ul>
                <div className="mt-2 text-xs text-zinc-500">Accepted when: {s.acceptance.join('; ')}.</div>
              </details>
            ))}
          </div>
        </Card>
      ))}
    </div>
  )
}
