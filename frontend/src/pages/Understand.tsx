import { useCallback, useEffect, useMemo, useState } from 'react'
import { api, type Enrichment, type Graph, type GraphNode, type Project } from '../api'
import { Alert, Badge, Button, Card, cx, Empty, Icon, Spinner, Stat } from '../components/ui'

const label = (n: GraphNode) => (n.owner ? `${n.owner}.${n.name}` : n.name)
const originTone = { model: 'blue', human: 'green', structure: 'amber' } as const
const originText = { model: 'analysed', human: 'edited by you', structure: 'structure only' } as const

export default function Understand({ project, onError, onChanged }: { project: Project; onError: (e: unknown) => void; onChanged: (e: Enrichment, enriching: Project['enriching']) => void }) {
  const [graph, setGraph] = useState<Graph | null>(null)
  const [picked, setPicked] = useState<string | null>(null)
  const [affects, setAffects] = useState<string[] | null>(null)
  const [query, setQuery] = useState('')
  const [starting, setStarting] = useState(false)
  const running = project.enriching
  const entries = project.enrichment?.nodes ?? {}
  const stats = project.enrichment?.stats

  useEffect(() => { api.graph(project.id).then(setGraph).catch(onError) }, [project.id, onError])

  const reload = useCallback(async () => {
    const p = await api.project(project.id)
    onChanged(p.enrichment, p.enriching)
  }, [project.id, onChanged])

  useEffect(() => {
    if (!running) return
    const t = setInterval(() => { reload().catch(onError) }, 1500)
    return () => clearInterval(t)
  }, [running, reload, onError])

  useEffect(() => {
    setAffects(null)
    if (!picked) return
    let alive = true
    api.impact(project.id, picked).then(r => { if (alive) setAffects(r.affects) }).catch(onError)
    return () => { alive = false }
  }, [picked, project.id, onError])

  const units = useMemo(() => (graph?.nodes ?? []).filter(n => n.kind === 'Class' || n.kind === 'Function'), [graph])
  const byModule = useMemo(() => {
    const q = query.trim().toLowerCase()
    const m = new Map<string, GraphNode[]>()
    for (const n of units) if (!q || label(n).toLowerCase().includes(q)) m.set(n.module ?? '', [...(m.get(n.module ?? '') ?? []), n])
    return [...m]
  }, [units, query])

  if (!graph) return <div className="skeleton h-80" />
  const node = graph.nodes.find(n => n.id === picked)
  const analyse = async (force: boolean) => {
    setStarting(true)
    try { await api.enrich(project.id, force); await reload() } catch (e) { onError(e) } finally { setStarting(false) }
  }
  const described = Object.values(entries).filter(e => e.origin !== 'structure').length
  const blocked = project.assessment.summary.blockers.length > 0

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Classes and functions" value={units.length} hint={`${graph.nodes.length} nodes in the graph`} />
        <Stat label="Relationships" value={graph.edges.length} hint="calls, uses, reads, writes, inheritance" />
        <Stat label="Described" value={`${described}/${units.length}`} tone={units.length > 0 && described === units.length ? 'good' : undefined} hint="what it does, what it becomes" />
        <Stat label="Claims removed" value={stats?.unsupported_claims_removed ?? 0} hint="not supported by the graph" />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={!!running || starting || blocked} onClick={() => analyse(false)}>
          {running || starting ? <Spinner /> : null}{running ? `Analysing ${running.done}/${running.total || '…'}` : described ? 'Update analysis' : 'Analyse meaning and target'}
        </Button>
        <p className="text-sm text-zinc-500">Uses the language model. Unchanged and hand-edited entries are kept. Skipping this is fine: a migration runs it by itself.</p>
        <div className="ml-auto flex gap-2">
          <Button size="sm" onClick={() => { window.location.href = `/api/projects/${project.id}/graph?format=cypher` }}>{Icon.download}Graph for Neo4j</Button>
        </div>
      </div>
      {stats?.problem && <Alert tone="amber">The analysis is incomplete: {stats.problem}</Alert>}

      <div className="grid gap-6 xl:grid-cols-[1fr_1.3fr]">
        <Card title="Units by module" pad={false} action={
          <input value={query} onChange={e => setQuery(e.target.value)} placeholder="Filter" aria-label="Filter units" className="h-8 w-40 rounded-md border border-zinc-200 bg-transparent px-2 text-xs dark:border-zinc-700" />}>
          <div className="max-h-[36rem] overflow-auto p-2">
            {byModule.map(([m, ns]) => (
              <div key={m} className="mb-2">
                <div className="px-2 py-1 font-mono text-xs text-zinc-500">{m}</div>
                {ns.map(n => {
                  const e = entries[n.id]
                  return (
                    <button key={n.id} onClick={() => setPicked(n.id)} aria-pressed={picked === n.id}
                      className={cx('flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm', picked === n.id ? 'bg-brand-50 dark:bg-brand-500/10' : 'hover:bg-zinc-50 dark:hover:bg-zinc-800/60')}>
                      <span className={cx('truncate font-mono text-xs', n.kind === 'Class' && 'font-semibold')}>{label(n)}</span>
                      {n.risks && n.risks.length > 0 && <Badge tone="amber">{n.risks.length} hazard{n.risks.length > 1 ? 's' : ''}</Badge>}
                      <span className="ml-auto">{e && <Badge tone={originTone[e.origin]}>{originText[e.origin]}</Badge>}</span>
                    </button>
                  )
                })}
              </div>
            ))}
            {byModule.length === 0 && <p className="p-3 text-sm text-zinc-500">Nothing matches.</p>}
          </div>
        </Card>
        {node ? <Detail key={node.id} node={node} graph={graph} project={project} affects={affects} onPick={setPicked} onError={onError} onSaved={reload} />
          : <Empty title="Pick a class or function">You will see what it does today, what it becomes in Rust, and everything that is affected when it changes.</Empty>}
      </div>
    </div>
  )
}

function Detail({ node, graph, project, affects, onPick, onError, onSaved }: {
  node: GraphNode; graph: Graph; project: Project; affects: string[] | null; onPick: (id: string) => void; onError: (e: unknown) => void; onSaved: () => Promise<void>
}) {
  const e = project.enrichment?.nodes?.[node.id]
  const [source, setSource] = useState(e?.source ?? '')
  const [target, setTarget] = useState(e?.target ?? '')
  const [busy, setBusy] = useState(false)
  useEffect(() => { setSource(e?.source ?? ''); setTarget(e?.target ?? '') }, [e?.source, e?.target])
  const save = async (body: { source?: string; target?: string; choice?: string }) => {
    setBusy(true)
    try { await api.editEnrichment(project.id, node.id, body); await onSaved() } catch (x) { onError(x) } finally { setBusy(false) }
  }
  const known = new Map(graph.nodes.map(n => [n.id, n]))
  const links = (title: string, ids: string[]) => ids.length > 0 && (
    <div><div className="text-xs font-medium text-zinc-500">{title}</div>
      <div className="mt-1 flex flex-wrap gap-1">{[...new Set(ids)].map(id => {
        const n = known.get(id)
        const jump = n?.kind === 'Class' || n?.kind === 'Function'
        return <button key={id} disabled={!jump} onClick={() => onPick(id)} className={cx('rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-xs dark:bg-zinc-800', jump && 'hover:bg-brand-100 dark:hover:bg-brand-500/20')}>{n ? label(n) : id}</button>
      })}</div></div>
  )
  const out = (...rels: string[]) => graph.edges.filter(x => x.from === node.id && rels.includes(x.rel)).map(x => x.to)
  const area = 'w-full resize-y rounded-lg border border-zinc-200 bg-transparent px-2.5 py-1.5 text-sm outline-none focus:border-brand-500 dark:border-zinc-700'
  return (
    <Card title={<span className="font-mono">{label(node)}</span>} action={<span className="font-mono text-xs text-zinc-500">{node.file}:{node.line}</span>}>
      <div className="space-y-4">
        {e ? (
          <>
            <label className="block"><span className="text-xs font-medium text-zinc-500">What it does today</span>
              <textarea className={area} rows={4} maxLength={1500} value={source} onChange={x => setSource(x.target.value)} /></label>
            <label className="block"><span className="text-xs font-medium text-zinc-500">What it becomes in Rust</span>
              <textarea className={area} rows={3} maxLength={1200} value={target} onChange={x => setTarget(x.target.value)} placeholder="Describe the target design" /></label>
            {(source !== e.source || target !== e.target) && <Button size="sm" variant="primary" disabled={busy} onClick={() => save({ source, target })}>Save</Button>}
            {e.note && <p className="text-xs text-amber-700 dark:text-amber-300">Taken from the structure only: {e.note}</p>}
            {e.decision && (
              <fieldset className="rounded-lg border border-brand-200 p-3 dark:border-brand-500/30"><legend className="px-1 text-xs font-medium">Your decision</legend>
                <p className="mb-2 text-sm">{e.decision.question}</p>
                {e.decision.options.map(o => (
                  <label key={o} className="flex items-start gap-2 py-0.5 text-sm"><input type="radio" className="mt-1" name={node.id} disabled={busy} checked={(e.decision!.choice ?? e.decision!.default) === o} onChange={() => save({ choice: o })} />{o}{o === e.decision!.default && <Badge>suggested</Badge>}</label>
                ))}
              </fieldset>
            )}
            {e.flow.length > 0 && <div><div className="text-xs font-medium text-zinc-500">Target control flow</div>
              <ul className="mt-1 space-y-0.5 text-xs">{e.flow.map((f, i) => <li key={i}>{f.source_node} → {f.target_node}{f.relationship && <span className="text-zinc-500"> ({f.relationship})</span>}</li>)}</ul></div>}
            <div><div className="text-xs font-medium text-zinc-500">Tasks</div><ul className="mt-1 list-disc pl-5 text-sm">{e.tasks.map(t => <li key={t}>{t}</li>)}</ul></div>
          </>
        ) : <p className="text-sm text-zinc-500">Not analysed yet. The relationships below come from the syntax tree.</p>}
        {node.risks && node.risks.length > 0 && <div className="flex flex-wrap gap-1">{node.risks.map(r => <Badge key={r} tone="amber">{r}</Badge>)}</div>}
        {links('Calls and uses', out('CALLS', 'USES', 'INHERITS'))}
        {links('Reads', out('READS'))}
        {links('Writes', out('WRITES'))}
        {affects === null ? <Spinner /> : affects.length ? links(`Affected when this changes (${affects.length})`, affects) : <p className="text-xs text-zinc-500">Nothing else is affected when this changes.</p>}
      </div>
    </Card>
  )
}
