import { useMemo, useState } from 'react'
import { api, type Job, type Project, type SignOff } from '../api'
import { DiffEditor } from '../components/Code'
import { Alert, Badge, Bar, Button, Card, cx, Empty, Icon, Pre, Ring, Stat, statusMeta } from '../components/ui'
import { fmtSecs, pct, type Theme } from '../hooks'

const confText = {
  high: 'High: every recorded input matches and the inputs reach ≥ 90% of the original\'s lines.',
  medium: 'Medium: every recorded input matches, but part of the original was not exercised, has no Rust counterpart, or differs when called directly.',
  low: 'Low: every recorded input matches, but much of the original was never executed by the tests.',
  none: 'Not equivalent on the recorded tests.',
}

export default function Report({ project, job, theme, onError, onSigned }: { project: Project; job: Job | null; theme: Theme; onError: (e: unknown) => void; onSigned: (s: SignOff) => void }) {
  const r = job?.result
  const rustFiles = useMemo(() => Object.keys(r?.files ?? {}).filter(f => f.endsWith('.rs')).sort((a, b) => (a === 'src/main.rs' ? 1 : b === 'src/main.rs' ? -1 : a.localeCompare(b))), [r])
  const [file, setFile] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  if (!job || !r) return <Empty title="No report yet">Run a migration first.</Empty>
  const current = file && r.files[file] ? file : rustFiles[0]
  const mod = r.modules.find(m => m.rust === current)
  const original = (mod?.files ?? Object.keys(r.original_files)).map(f => (mod && mod.files.length > 1 ? `// ===== ${f}\n` : '') + (r.original_files[f] ?? '')).join('\n\n')
  const ev = r.evidence, q = r.quality
  const meta = statusMeta[r.status]

  return (
    <div className="space-y-6">
      <div className={cx('rounded-xl border p-5 animate-slide-up', r.status === 'equivalent' ? 'border-emerald-200 bg-gradient-to-br from-emerald-50 to-white dark:border-emerald-900/50 dark:from-emerald-950/40 dark:to-zinc-900' : 'border-amber-200 bg-gradient-to-br from-amber-50 to-white dark:border-amber-900/50 dark:from-amber-950/30 dark:to-zinc-900')}>
        <div className="flex flex-wrap items-center gap-3">
          <Badge tone={meta?.tone} className="text-sm">{meta?.label ?? r.status}</Badge>
          {r.status === 'equivalent' && <Badge tone={r.confidence === 'high' ? 'green' : r.confidence === 'medium' ? 'blue' : 'amber'}>confidence: {r.confidence}</Badge>}
          <span className="text-sm text-zinc-600 dark:text-zinc-400">{fmtSecs(r.seconds)} · sandbox: {r.sandbox} · {r.usage.calls} LLM calls{r.usage.cached ? ` (+${r.usage.cached} cached)` : ''}</span>
          <div className="ml-auto flex gap-2">
            <Button onClick={() => { navigator.clipboard.writeText(r.files[current] ?? ''); setCopied(true); setTimeout(() => setCopied(false), 1500) }}>{copied ? 'Copied' : 'Copy file'}</Button>
            <Button onClick={() => { window.location.href = `/api/jobs/${job.id}/report` }}>Report only (.md)</Button>
            <Button variant="primary" onClick={() => { window.location.href = `/api/jobs/${job.id}/download` }}>{Icon.download}Download Cargo project</Button>
          </div>
        </div>
        <p className="mt-3 text-sm">{confText[r.confidence]}</p>
        {r.explanation && (
          <div className="mt-3 rounded-lg bg-white/60 p-3 dark:bg-zinc-950/40">
            <p className="text-sm font-medium">{r.explanation.title}</p>
            <p className="mt-1 text-sm text-zinc-600 dark:text-zinc-400">{r.explanation.detail}</p>
            {r.explanation.next_steps.length > 0 && <ul className="mt-2 list-disc space-y-0.5 pl-5 text-sm">{r.explanation.next_steps.map(s => <li key={s}>{s}</li>)}</ul>}
          </div>
        )}
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Tests matching original" value={`${ev.tests_passed}/${ev.tests_total}`} tone={ev.tests_passed === ev.tests_total && ev.tests_total ? 'good' : 'bad'}
          hint={Object.entries(ev.inputs_by_origin).map(([k, v]) => `${v} ${k}`).join(' · ') || '—'} />
        <Stat label="Line coverage of original" value={pct(ev.line_coverage)} tone={(ev.line_coverage ?? 0) >= 0.9 ? 'good' : 'warn'} hint="lines the tests executed" />
        <Stat label="Branch coverage" value={pct(ev.branch_coverage)} tone={(ev.branch_coverage ?? 0) >= 0.8 ? 'good' : 'warn'} hint={ev.flaky_dropped ? `${ev.flaky_dropped} nondeterministic inputs dropped` : 'decision outcomes exercised'} />
        <Stat label="Repairs" value={r.attempts.module_fixes + r.attempts.verify_rounds - 1} hint={`${r.attempts.module_fixes} compile · ${Math.max(0, r.attempts.verify_rounds - 1)} behavioural`} />
      </div>

      {!!r.unfinished && <Alert><b>{r.unfinished} function bodies are unfinished.</b> They contain <code>todo!()</code> and panic when called.</Alert>}
      {!!ev.rejected && <Alert tone="amber">{ev.rejected} generated input(s) made the original hang, crash hard or flood its output. They could not be compared.</Alert>}
      {r.library && <Alert tone="blue">This is a library, so it was run through a generated driver (<code>src/main.rs</code>) that calls its functions. Use <code>src/lib.rs</code> from your own code.</Alert>}
      {ev.no_input && <Alert tone="blue">This program reads no input, so its behaviour is a single deterministic run. It was compared once, and the coverage figures show how much of the code that run executed. No test inputs were generated.</Alert>}

      <div className="grid gap-6 lg:grid-cols-[1fr_1fr]">
        {q && (
          <Card title="Idiom & safety">
            <div className="flex items-center gap-6">
              <Ring value={q.score / 100} label="score" />
              <dl className="grid flex-1 grid-cols-2 gap-x-6 gap-y-2 text-sm">
                <dt className="text-zinc-500">unsafe</dt><dd className={cx('tabular-nums', q.unsafe ? 'text-red-600' : 'text-emerald-600')}>{q.unsafe}</dd>
                <dt className="text-zinc-500">clippy warnings</dt><dd className="tabular-nums">{q.clippy_warnings}</dd>
                <dt className="text-zinc-500">unwrap / expect</dt><dd className="tabular-nums">{q.unwraps}</dd>
                <dt className="text-zinc-500">clone()</dt><dd className="tabular-nums">{q.clones}</dd>
                <dt className="text-zinc-500">Rc / RefCell</dt><dd className="tabular-nums">{q.shared_mutability}</dd>
                <dt className="text-zinc-500">Rust LOC</dt><dd className="tabular-nums">{q.loc}</dd>
              </dl>
            </div>
            {r.attempts.refine_accepted && <p className="mt-3 text-xs text-emerald-700 dark:text-emerald-400">A clippy clean-up was applied after re-running every test.</p>}
            {Object.keys(q.clippy_by_lint).length > 0 && <div className="mt-3 flex flex-wrap gap-1">{Object.entries(q.clippy_by_lint).map(([k, v]) => <Badge key={k}>{k.replace('clippy::', '')} ×{v}</Badge>)}</div>}
          </Card>
        )}
        <Card title="Modules">
          <ul className="space-y-2">
            {r.modules.map(m => (
              <li key={m.id} className="flex items-center gap-3 text-sm">
                <span className={cx('h-2 w-2 rounded-full', m.status === 'failed' ? 'bg-red-500' : 'bg-emerald-500')} />
                <button className="font-mono text-xs hover:text-brand-600" onClick={() => setFile(m.rust)}>{m.rust}</button>
                <span className="truncate text-xs text-zinc-500">← {m.files.join(', ')}</span>
                {m.fixes > 0 && <Badge tone="amber" className="ml-auto">{m.fixes} fix{m.fixes > 1 ? 'es' : ''}</Badge>}
              </li>
            ))}
          </ul>
          {r.performance.ratio && (
            <div className="mt-4 border-t border-zinc-100 pt-3 text-sm dark:border-zinc-800">
              <div className="flex justify-between"><span className="text-zinc-500">Total wall time on tests</span><span className="tabular-nums">original {r.performance.original_s}s · Rust {r.performance.rust_s}s</span></div>
              <p className="mt-1 text-xs text-zinc-500">{r.performance.note}</p>
            </div>
          )}
        </Card>
      </div>

      {r.mutation && r.mutation.planted > 0 && (
        <Card title={`How good are the tests? They catch ${r.mutation.caught} of ${r.mutation.planted} planted bugs`}>
          <p className="text-sm text-zinc-600 dark:text-zinc-400">Small bugs were planted in the finished Rust, one at a time. The first tests caught {r.mutation.caught_first}; {r.mutation.added_tests} tests were added for the others.{r.mutation.real_bugs > 0 && ' These tests also exposed a real bug in the translation, which was sent back for repair.'}</p>
          {r.mutation.missed.length > 0 && <details className="mt-2 text-sm"><summary className="cursor-pointer">Not noticed by any test ({r.mutation.missed.length}). Some cannot change any output.</summary>
            <ul className="mt-2 space-y-2">{r.mutation.missed.map((m, i) => <li key={i}><Badge>{m.kind}</Badge> <span className="text-xs text-zinc-500">{m.path}:{m.line}</span><Pre>{`- ${m.was}\n+ ${m.now}`}</Pre></li>)}</ul></details>}
        </Card>
      )}

      {r.conformance && (
        <Card title={`Structural mapping: ${r.conformance.mapped} of ${r.conformance.total} classes and functions have a Rust counterpart`}>
          {r.conformance.missing.length === 0 ? <p className="text-sm text-emerald-700 dark:text-emerald-400">Nothing was left out.</p> : (
            <ul className="space-y-1 text-sm">{r.conformance.missing.map(m => <li key={m.id} className="flex items-center gap-2"><Badge tone="red">missing</Badge><span className="font-mono text-xs">{m.name}</span><span className="text-xs text-zinc-500">{m.file}:{m.line}</span></li>)}</ul>
          )}
        </Card>
      )}

      {r.contract && r.contract.rows.length > 0 && (
        <Card title={`Migration contract: followed ${r.contract.followed} of ${r.contract.total} decisions`} pad={false}
          action={<span className="text-xs text-zinc-500">what the translator did with each class / library decision</span>}>
          <div className="max-h-96 overflow-auto">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-white text-left text-xs text-zinc-500 dark:bg-zinc-900"><tr><th className="px-4 py-2 font-medium">Decision</th><th className="font-medium">Expected</th><th className="font-medium">Result</th><th className="px-4 font-medium">Where</th></tr></thead>
              <tbody>
                {r.contract.rows.map((c, i) => (
                  <tr key={i} className="border-t border-zinc-100 dark:border-zinc-800">
                    <td className="px-4 py-1.5"><span className="font-mono text-xs">{c.name}</span> <Badge>{c.kind}</Badge></td>
                    <td className="text-xs text-zinc-600 dark:text-zinc-400">{c.expected}</td>
                    <td><Badge tone={c.followed ? 'green' : 'amber'}>{c.followed ? 'followed' : 'deviated'}</Badge></td>
                    <td className="px-4 font-mono text-xs text-zinc-500">{c.where || c.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {r.ub && r.ub.checked && (
        r.ub.inputs > 0 ? (
          <Alert tone="amber">
            <b>Undefined behaviour in your ORIGINAL program.</b> {r.ub.inputs} generated input(s) made it (built with AddressSanitizer + UBSan) read out of bounds or overflow.
            Those inputs were set aside, since no translation can be judged against them, and the original code should be fixed.
            {r.ub.examples.map((e, i) => <div key={i} className="mt-1 font-mono text-xs break-all">{e.report}</div>)}
          </Alert>
        ) : <Alert tone="blue">The original was also run under AddressSanitizer and UBSan on every test input: no undefined behaviour was found, so the recorded outputs are trustworthy references.</Alert>
      )}

      {r.items && Object.keys(r.items).length > 0 && (
        <Card title="Function-by-function translation" pad={false}>
          <div className="max-h-80 overflow-auto"><table className="w-full text-sm">
            <thead className="sticky top-0 bg-white text-left text-xs text-zinc-500 dark:bg-zinc-900"><tr><th className="px-4 py-2 font-medium">Module</th><th className="font-medium">Item</th><th className="font-medium">Result</th><th className="px-4 font-medium">Repairs</th></tr></thead>
            <tbody>{Object.entries(r.items).flatMap(([unit, its]) => its.map(it => (
              <tr key={unit + it.id} className="border-t border-zinc-100 dark:border-zinc-800"><td className="px-4 py-1.5 font-mono text-xs">{unit}</td><td className="font-mono text-xs">{it.id}</td>
                <td><Badge tone={it.status === 'done' ? 'green' : it.status === 'fixed' ? 'blue' : it.status === 'failed' ? 'red' : 'zinc'}>{it.status}</Badge></td><td className="px-4 tabular-nums">{it.fixes}</td></tr>
            )))}</tbody>
          </table></div>
        </Card>
      )}

      {r.bridges && r.bridges.length > 0 && (
        <Card title="Migrate one module at a time" action={<span className="text-xs text-zinc-500">included in the download under bridges/</span>}>
          <p className="mb-3 text-sm text-zinc-600 dark:text-zinc-400">Companies rarely switch everything at once. Each bridge below lets your ORIGINAL program use the Rust version of one module while the rest stays {project.language === 'cpp' ? 'C++' : 'Python'}; it was built and run on the recorded tests.</p>
          <ul className="space-y-2">{r.bridges.map(b => (
            <li key={b.unit} className="flex flex-wrap items-center gap-3 rounded-lg border border-zinc-100 p-3 text-sm dark:border-zinc-800">
              <span className="font-mono text-xs">{b.unit}</span>
              <Badge tone={b.status === 'verified' ? 'green' : b.status === 'mismatch' ? 'amber' : 'zinc'}>{b.status === 'verified' ? 'verified through the bridge' : b.status.replace('_', ' ')}</Badge>
              {b.tests_total != null && <span className="text-xs text-zinc-500">{b.tests_passed}/{b.tests_total} tests</span>}
              {b.reason && <span className="text-xs text-zinc-500">{b.reason}</span>}
            </li>
          ))}</ul>
        </Card>
      )}

      {r.unit && (
        <Card title="Function-level verification" action={<Badge tone={r.unit.status === 'equivalent' ? 'green' : r.unit.status === 'partial' ? 'amber' : 'zinc'}>{r.unit.status}</Badge>}>
          {r.unit.status === 'skipped' ? (
            <p className="text-sm text-zinc-600 dark:text-zinc-400">Not run: {r.unit.reason}</p>
          ) : (
            <div className="space-y-3 text-sm">
              <p>Individual functions were called directly with generated arguments in both the original and the Rust: <b>{r.unit.tests_passed}/{r.unit.tests_total}</b> calls matched, line coverage of the original with these calls <b>{pct(r.unit.line_coverage)}</b>{r.unit.coverage_gain ? <> (+{pct(r.unit.coverage_gain)} beyond what the program run reaches)</> : null}.</p>
              <div className="flex flex-wrap gap-1">{r.unit.functions.map(f => <Badge key={f}>{f}</Badge>)}</div>
              {r.unit.failures.map((f, i) => (
                <div key={i} className="grid gap-3 md:grid-cols-3">
                  <div><div className="mb-1 text-xs font-medium text-zinc-500">Call</div><Pre>{f.stdin}</Pre></div>
                  <div><div className="mb-1 text-xs font-medium text-zinc-500">Original</div><Pre>{f.expected || '(empty)'}</Pre></div>
                  <div><div className="mb-1 text-xs font-medium text-zinc-500">Rust</div><Pre>{f.actual || '(empty)'}</Pre></div>
                </div>
              ))}
            </div>
          )}
        </Card>
      )}

      {r.failures.length > 0 && (
        <Card title={`Remaining differences (${r.failures.length})`}>
          <div className="space-y-4">
            {r.failures.map((f, i) => (
              <div key={i} className="grid gap-3 md:grid-cols-3">
                <div><div className="mb-1 text-xs font-medium text-zinc-500">Input{f.minimized ? ' (minimised)' : ''}</div><Pre>{f.minimized || f.stdin || '(empty)'}</Pre></div>
                <div><div className="mb-1 text-xs font-medium text-zinc-500">Original output</div><Pre>{f.expected || '(empty)'}</Pre></div>
                <div><div className="mb-1 text-xs font-medium text-zinc-500">Rust output</div><Pre>{f.actual || '(empty)'}</Pre></div>
              </div>
            ))}
          </div>
        </Card>
      )}

      {Object.keys(ev.uncovered).length > 0 && (
        <Alert tone="amber">Never executed by any test (review these by hand): {Object.entries(ev.uncovered).map(([f, ls]) => `${f} lines ${ls.slice(0, 15).join(', ')}${ls.length > 15 ? '…' : ''}`).join('; ')}</Alert>
      )}

      {rustFiles.length > 0 && (
        <Card pad={false} title="Side-by-side" action={
          <div className="flex flex-wrap gap-1">
            {rustFiles.map(f => <button key={f} onClick={() => setFile(f)} className={cx('rounded-md px-2 py-1 font-mono text-xs transition-colors', f === current ? 'bg-brand-600 text-white' : 'hover:bg-zinc-100 dark:hover:bg-zinc-800')}>{f.replace('src/', '')}</button>)}
          </div>}>
          <div className="flex border-b border-zinc-100 text-xs text-zinc-500 dark:border-zinc-800">
            <span className="w-1/2 px-4 py-1.5">{mod ? mod.files.join(' + ') : 'original'}</span><span className="w-1/2 px-4 py-1.5">{current}</span>
          </div>
          <div className="h-[34rem]">
            <DiffEditor original={original} modified={r.files[current] ?? ''} originalLanguage={project.language === 'cpp' ? 'cpp' : 'python'} modifiedLanguage="rust"
              theme={theme === 'dark' ? 'vs-dark' : 'light'}
              options={{ readOnly: true, renderSideBySide: true, minimap: { enabled: false }, fontSize: 12.5, scrollBeyondLastLine: false, automaticLayout: true, renderOverviewRuler: false, ignoreTrimWhitespace: true }} />
          </div>
        </Card>
      )}

      {r.tests.length > 0 && (
        <Card title={`Recorded tests (${r.tests.length})`} action={<span className="text-xs text-zinc-500">included in the download as a cargo test suite</span>}>
          <div className="grid max-h-80 gap-2 overflow-auto sm:grid-cols-2 xl:grid-cols-3">
            {r.tests.map((t, i) => (
              <details key={i} className="rounded-lg border border-zinc-100 p-2 text-xs dark:border-zinc-800">
                <summary className="flex cursor-pointer items-center gap-2"><span className="tabular-nums text-zinc-400">#{i + 1}</span><Badge>{t.origin}</Badge><span className="truncate font-mono">{[...(t.args ?? []), t.stdin].join(' ').replace(/\n/g, ' ⏎ ').slice(0, 40)}</span></summary>
                <div className="mt-2 grid gap-2">
                  {t.args && <Pre>{'arguments: ' + JSON.stringify(t.args)}</Pre>}
                  {Object.entries(t.files ?? {}).map(([n, b]) => <Pre key={n}>{`file ${n}:\n${b}`}</Pre>)}
                  {(t.stdin || !t.args) && <Pre>{t.stdin || '(no input)'}</Pre>}<Pre>{t.expected || '(no output)'}</Pre>
                  {t.exit && <Pre>{t.exit.crash ? `must fail: ${t.exit.crash}` : `exit status ${t.exit.code}\n${t.exit.stderr ?? ''}`}</Pre>}
                  {Object.entries(t.expected_files ?? {}).filter(([n, b]) => t.files?.[n] !== b).map(([n, b]) => <Pre key={n}>{`written to ${n}:\n${b}`}</Pre>)}
                </div>
              </details>
            ))}
          </div>
          <div className="mt-3"><Bar value={ev.tests_total ? ev.tests_passed / ev.tests_total : 0} tone={ev.tests_passed === ev.tests_total ? 'green' : 'amber'} /></div>
        </Card>
      )}
      <SignOffCard job={job} onError={onError} onSigned={onSigned} />
    </div>
  )
}

function SignOffCard({ job, onError, onSigned }: { job: Job; onError: (e: unknown) => void; onSigned: (s: SignOff) => void }) {
  const [reviewer, setReviewer] = useState(job.signoff?.reviewer ?? '')
  const [note, setNote] = useState(job.signoff?.note ?? '')
  const [err, setErr] = useState('')
  const field = 'w-full rounded-lg border border-zinc-200 bg-transparent px-3 py-2 text-sm outline-none focus:border-brand-500 dark:border-zinc-700'
  const sign = async (decision: SignOff['decision']) => {
    setErr('')
    try { onSigned(await api.signOff(job.id, { decision, reviewer: reviewer.trim(), note })) } catch (e) { if (e instanceof Error && e.message) setErr(e.message); else onError(e) }
  }
  return (
    <Card title="Sign-off" action={job.signoff ? <Badge tone={job.signoff.decision === 'approved' ? 'green' : 'amber'}>{job.signoff.decision} by {job.signoff.reviewer}, {job.signoff.date}</Badge> : <Badge>not signed off</Badge>}>
      <p className="mb-3 text-sm text-zinc-600 dark:text-zinc-400">Tests are evidence, not proof. A person should read the points above and the code before this replaces the original. The decision is included in the report and the download.</p>
      <div className="grid gap-2 md:grid-cols-[14rem_1fr]">
        <input className={field} placeholder="Your name" aria-label="Reviewer" maxLength={120} value={reviewer} onChange={e => setReviewer(e.target.value)} />
        <input className={field} placeholder={job.status === 'equivalent' ? 'Note (optional)' : 'Why is this acceptable although it is not verified?'} aria-label="Note" maxLength={2000} value={note} onChange={e => setNote(e.target.value)} />
      </div>
      {err && <p className="mt-2 text-sm text-red-600">{err}</p>}
      <div className="mt-3 flex gap-2">
        <Button variant="primary" disabled={!reviewer.trim() || (job.status !== 'equivalent' && !note.trim())} onClick={() => sign('approved')}>Approve</Button>
        <Button disabled={!reviewer.trim()} onClick={() => sign('changes requested')}>Request changes</Button>
      </div>
    </Card>
  )
}
