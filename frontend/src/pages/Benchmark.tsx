import { Fragment, useEffect, useState } from 'react'
import { api, type Benchmark as B, type BenchConfig } from '../api'
import { Badge, Card, Empty, Stat } from '../components/ui'
import { pct } from '../hooks'

const LABELS: Record<string, string> = {
  full: 'This tool, everything on',
  'no-contract': 'without the migration contract',
  'no-enrich': 'without enrichment',
  'no-skills': 'without skill files',
  'no-repair': 'without behavioural repair',
  'no-targeting': 'without targeted inputs',
  'no-mutants': 'without planted bugs',
  'before-fixes': 'This tool, before the fixes',
  'compile-loop': 'AI + compiler errors',
  oneshot: 'AI, one request',
  py2many: 'py2many (Python only)',
}
const ORDER = Object.keys(LABELS)

function Share({ c }: { c: BenchConfig }) {
  const [lo, hi] = c.ci95
  return (
    <div className="flex items-center gap-3">
      <span className="w-20 font-medium tabular-nums">{c.correct}/{c.runs} <span className="font-normal text-zinc-500">{pct(c.share)}</span></span>
      <div className="relative h-2 w-32 rounded bg-zinc-100 dark:bg-zinc-800" title={`95% interval ${pct(lo)} to ${pct(hi)}`}>
        <div className="absolute inset-y-0 left-0 rounded bg-brand-500" style={{ width: `${100 * (c.share ?? 0)}%` }} />
        <div className="absolute top-1/2 h-px bg-zinc-900 dark:bg-zinc-100" style={{ left: `${100 * lo}%`, width: `${100 * (hi - lo)}%` }} />
      </div>
    </div>
  )
}

export default function Benchmark({ onError }: { onError: (e: unknown) => void }) {
  const [b, setB] = useState<B | null>(null)
  useEffect(() => { api.benchmark().then(setB).catch(onError) }, [onError])
  if (!b) return <div className="mx-auto max-w-6xl space-y-3 p-6"><div className="skeleton h-8 w-48" /><div className="skeleton h-64" /></div>
  if (!b.available || !b.models || !b.programs) return (
    <div className="mx-auto max-w-3xl p-6">
      <Empty title="No benchmark results yet">Run <code className="font-mono">python -m scripts.benchmark run full</code> and then <code className="font-mono">report</code> in <code>backend/</code>.</Empty>
    </div>
  )
  const models = Object.entries(b.models).filter(([, c]) => c.full)
  const tool = Object.values(b.models).find(c => c.py2many)?.py2many
  const [main, configs] = models[0] ?? ['', {} as Record<string, BenchConfig>]
  const full = configs.full
  const names = Object.keys(b.programs)
  const shown = ['full', 'compile-loop', 'oneshot'].filter(c => configs[c])
  return (
    <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6">
      <div className="animate-fade-in">
        <h1 className="text-2xl font-semibold tracking-tight">Benchmark</h1>
        <p className="mt-1 text-sm text-zinc-500">
          {names.length} open-source programs, {b.tests} held-out tests ({b.error_exits} of them error exits), {b.generated}. No method sees these tests.
          A program counts as correct only when every one of them matches.
        </p>
      </div>
      {full && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Stat label="This tool: correct" value={pct(full.share)} tone="good" hint={`${full.correct} of ${full.runs} runs`} />
          <Stat label="AI, one request: correct" value={pct(configs.oneshot?.share)} hint={configs.oneshot ? `${configs.oneshot.correct} of ${configs.oneshot.runs} runs` : ''} />
          <Stat label="Wrong claims" value={`${full.wrong_claims}/${full.claims}`} hint="said equivalent, but a held-out test differs" />
          <Stat label="Planted bugs caught" value={full.planted ? pct(full.caught / full.planted) : '—'} hint={full.planted ? `${pct(full.caught_first / full.planted)} by the first tests` : ''} />
        </div>
      )}
      <Card title="Configurations" pad={false}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-zinc-500"><tr>
              <th className="px-4 py-2 font-medium">Method</th><th className="font-medium">Correct</th><th className="font-medium">Ignoring layout</th><th className="font-medium">Compiles</th>
              <th className="font-medium">Tests passed</th><th className="font-medium">Wrong claims</th><th className="font-medium">Model calls</th><th className="px-4 font-medium">Time</th></tr></thead>
            <tbody>
              {[...models, ...(tool ? [['no model', { py2many: tool }] as [string, Record<string, BenchConfig>]] : [])].map(([model, cs]) => (
                <Fragment key={model}>
                  <tr className="border-t border-zinc-100 bg-zinc-50 dark:border-zinc-800 dark:bg-zinc-900"><td colSpan={8} className="px-4 py-1.5 font-mono text-xs text-zinc-500">{model}</td></tr>
                  {ORDER.filter(k => cs[k]).map(k => {
                    const c = cs[k]
                    return (
                      <tr key={k} className="border-t border-zinc-100 dark:border-zinc-800">
                        <td className={`px-4 py-2 ${k === 'full' ? 'font-medium' : ''}`}>{LABELS[k]}</td>
                        <td><Share c={c} /></td>
                        <td className="tabular-nums">{c.correct_loose}/{c.runs}</td>
                        <td className="tabular-nums">{c.compiles}/{c.runs}</td>
                        <td className="tabular-nums">{pct(c.test_pass_rate)}</td>
                        <td className="tabular-nums">{c.claims ? `${c.wrong_claims}/${c.claims}` : '—'}</td>
                        <td className="tabular-nums">{c.calls ? Math.round(c.calls) : '—'}</td>
                        <td className="px-4 tabular-nums text-zinc-500">{Math.round(c.seconds ?? 0)}s</td>
                      </tr>
                    )
                  })}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <Card title="Held-out tests passed per program" pad={false} action={<span className="text-xs text-zinc-500">{main}, one figure per repeat</span>}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-zinc-500"><tr><th className="px-4 py-2 font-medium">Program</th><th className="font-medium">Tests</th>{shown.map(c => <th key={c} className="font-medium">{LABELS[c]}</th>)}</tr></thead>
            <tbody>
              {names.map(n => {
                const p = b.programs![n]
                return (
                  <tr key={n} className="border-t border-zinc-100 dark:border-zinc-800">
                    <td className="px-4 py-2 font-medium">{n}</td>
                    <td className="tabular-nums text-zinc-500">{p.tests}</td>
                    {shown.map(c => (
                      <td key={c}><span className="flex gap-1">{(p.rows[main]?.[c] ?? []).map((x, i) => <Badge key={i} tone={x === p.tests ? 'green' : x ? 'amber' : 'red'}>{x}</Badge>)}</span></td>
                    ))}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Card>
    </div>
  )
}
