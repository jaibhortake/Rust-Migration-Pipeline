import { useEffect, useState } from 'react'
import { api, type SettingsView } from '../api'
import { Alert, Badge, Button, Card, Hint, Spinner } from '../components/ui'

export default function Settings({ onError }: { onError: (e: unknown) => void }) {
  const [s, setS] = useState<SettingsView | null>(null)
  const [tests, setTests] = useState<Record<string, { busy: boolean; ok?: boolean; text?: string }>>({})
  useEffect(() => { api.settings().then(setS).catch(onError) }, [onError])

  const test = async (id: string) => {
    setTests(t => ({ ...t, [id]: { busy: true } }))
    try {
      const r = await api.testProvider(id)
      setTests(t => ({ ...t, [id]: { busy: false, ok: r.ok, text: r.ok ? `works (replied “${r.reply}”)` : r.error } }))
    } catch (e) { setTests(t => ({ ...t, [id]: { busy: false, ok: false, text: e instanceof Error ? e.message : String(e) } })) }
  }

  if (!s) return <div className="mx-auto max-w-4xl space-y-3 p-6"><div className="skeleton h-8 w-40" /><div className="skeleton h-48" /></div>
  return (
    <div className="mx-auto max-w-4xl space-y-6 p-4 sm:p-8">
      <div className="animate-fade-in"><h1 className="text-2xl font-semibold tracking-tight">Settings</h1><p className="mt-1 text-sm text-zinc-500">Which AI models the migrator may use, and the limits it runs under.</p></div>
      <Hint title="Keys live in your .env file, not in the browser">
        Add a key to <code className="font-mono">.env</code> (see <code className="font-mono">.env.example</code>) and restart the server. The providers are tried in the order below; if one is
        missing or fails, the next takes over. Small jobs such as test-input generation go to <b>{s.cheap_llm}</b> first.
      </Hint>
      <Card title="LLM providers" pad={false}>
        <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {[...s.providers].sort((a, b) => s.order.indexOf(a.id) - s.order.indexOf(b.id)).map((p, i) => {
            const t = tests[p.id]
            return (
              <li key={p.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
                <span className="grid h-6 w-6 place-items-center rounded-full bg-zinc-100 text-xs font-semibold text-zinc-500 dark:bg-zinc-800">{i + 1}</span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-2"><span className="font-medium">{p.label}</span>{p.configured ? <Badge tone="green">configured</Badge> : <Badge>not set</Badge>}</div>
                  <div className="text-xs text-zinc-500">{p.model} · {p.detail}{!p.configured && <> · set <code className="font-mono">{p.env}</code></>}</div>
                  {t?.text && <div className={`mt-1 text-xs ${t.ok ? 'text-emerald-600' : 'text-red-600'}`}>{t.text}</div>}
                </div>
                <Button size="sm" disabled={!p.configured || t?.busy} onClick={() => test(p.id)}>{t?.busy && <Spinner className="h-3 w-3" />}Test connection</Button>
              </li>
            )
          })}
        </ul>
      </Card>
      <div className="grid gap-6 md:grid-cols-2">
        <Card title="Features">
          <ul className="space-y-2 text-sm">
            {[['enrichment', 'Analysis before translation'], ['unit_tests', 'Function-level checks'], ['item_translation', 'Per-function translation'], ['bridges', 'Incremental-migration bridges'], ['ub_check', 'Undefined-behaviour check (C++)']].map(([k, label]) => (
              <li key={k} className="flex items-center gap-2">{s.features[k] ? <Badge tone="green">on</Badge> : <Badge>off</Badge>}{label}</li>
            ))}
          </ul>
        </Card>
        <Card title="Limits & safety">
          <dl className="grid grid-cols-2 gap-y-1.5 text-sm">
            <dt className="text-zinc-500">Upload</dt><dd>{s.limits.max_upload_mb} MB · {s.limits.max_files} files</dd>
            <dt className="text-zinc-500">Parallel jobs</dt><dd>{s.limits.max_concurrent_jobs}</dd>
            <dt className="text-zinc-500">Per job</dt><dd>{s.limits.sandbox_cpus} CPU · {s.limits.sandbox_memory} RAM</dd>
            <dt className="text-zinc-500">Network in sandbox</dt><dd>none</dd>
            <dt className="text-zinc-500">Login</dt><dd>{s.login_required ? 'required' : 'off (local use)'}</dd>
          </dl>
        </Card>
      </div>
      {!s.login_required && <Alert tone="blue">Login is off, so anyone who can reach this server can use it. Set <code className="font-mono">ADMIN_PASSWORD</code> and <code className="font-mono">SESSION_SECRET</code> before exposing it on a network.</Alert>}
    </div>
  )
}
