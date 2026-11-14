import { useCallback, useEffect, useState } from 'react'
import { api, Unauthorized, type Health, type ProjectSummary } from './api'
import { Alert, Button, cx, Icon, statusMeta } from './components/ui'
import { ago, useRoute, useTheme } from './hooks'
import Benchmark from './pages/Benchmark'
import Home from './pages/Home'
import Login from './pages/Login'
import NewProject from './pages/NewProject'
import ProjectView from './pages/ProjectView'
import Settings from './pages/Settings'

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null)
  useTheme()
  useEffect(() => { api.me().then(() => setAuthed(true)).catch(() => setAuthed(false)) }, [])
  if (authed === null) return <div className="grid h-full place-items-center"><div className="skeleton h-10 w-40" /></div>
  if (!authed) return <Login onDone={() => setAuthed(true)} />
  return <Shell onLogout={() => setAuthed(false)} />
}

const NAV: { id: string; label: string; icon: React.ReactNode; hint: string }[] = [
  { id: '', label: 'Dashboard', icon: Icon.home, hint: 'Your projects and how it works' },
  { id: 'new', label: 'New migration', icon: Icon.plus, hint: 'Upload code to assess and migrate' },
  { id: 'benchmark', label: 'Benchmark', icon: Icon.chart, hint: 'Measured results' },
  { id: 'settings', label: 'Settings', icon: Icon.gear, hint: 'LLM providers and limits' },
]

function Shell({ onLogout }: { onLogout: () => void }) {
  const [route, go] = useRoute()
  const [theme, toggleTheme] = useTheme()
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null)
  const [health, setHealth] = useState<Health | null>(null)
  const [error, setError] = useState('')
  const [nav, setNav] = useState(false)

  const onError = useCallback((e: unknown) => {
    if (e instanceof Unauthorized) onLogout()
    else setError(e instanceof Error ? e.message : String(e))
  }, [onLogout])
  const refresh = useCallback(() => { api.projects().then(setProjects).catch(onError) }, [onError])
  useEffect(() => { refresh(); api.health().then(setHealth).catch(() => {}) }, [refresh])
  useEffect(() => { setNav(false); setError('') }, [route.join('/')])

  const [page, pid, tab] = route
  const section = page === 'p' ? 'project' : page ?? ''
  const sandboxBad = health && !health.sandbox.ready
  const noLlm = health && health.llm.length === 0

  return (
    <div className="flex h-full">
      {/* left rail */}
      <aside className={cx('fixed inset-y-0 left-0 z-40 flex w-64 shrink-0 flex-col border-r border-zinc-200 bg-white transition-transform duration-200 lg:static lg:translate-x-0 dark:border-zinc-800 dark:bg-zinc-950',
        nav ? 'translate-x-0 shadow-2xl' : '-translate-x-full')}>
        <a href="#/" className="flex h-16 shrink-0 items-center gap-3 px-5">
          {Icon.logo}
          <div className="leading-tight"><div className="font-semibold tracking-tight">Rust Migrator</div><div className="text-[11px] text-zinc-500">C++ / Python → Rust</div></div>
        </a>
        <nav className="space-y-0.5 px-3" aria-label="Main">
          {NAV.map(n => {
            const active = section === n.id || (n.id === '' && section === 'project')
            return (
              <a key={n.id} href={`#/${n.id}`} title={n.hint}
                className={cx('flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
                  active ? 'bg-brand-50 text-brand-700 dark:bg-brand-500/10 dark:text-brand-200' : 'text-zinc-600 hover:bg-zinc-100 dark:text-zinc-400 dark:hover:bg-zinc-900')}>
                <span className={active ? 'text-brand-600 dark:text-brand-300' : 'text-zinc-400'}>{n.icon}</span>{n.label}
              </a>
            )
          })}
        </nav>
        <div className="mt-5 px-6 pb-1 text-[11px] font-semibold tracking-wider text-zinc-400 uppercase">Recent projects</div>
        <div className="flex-1 space-y-0.5 overflow-auto px-3 pb-3">
          {projects === null && [0, 1, 2].map(i => <div key={i} className="skeleton mx-1 my-2 h-9" />)}
          {projects?.length === 0 && <p className="px-3 py-2 text-xs text-zinc-500">Nothing yet. Start with “New migration”.</p>}
          {projects?.slice(0, 12).map(p => (
            <a key={p.id} href={`#/p/${p.id}`}
              className={cx('flex items-center gap-2.5 rounded-lg px-3 py-1.5 transition-colors', pid === p.id ? 'bg-zinc-100 dark:bg-zinc-800/80' : 'hover:bg-zinc-50 dark:hover:bg-zinc-900')}>
              <span className={cx('h-2 w-2 shrink-0 rounded-full', statusMeta[p.status]?.dot ?? 'bg-zinc-400')} title={statusMeta[p.status]?.label} />
              <span className="min-w-0 flex-1 truncate text-sm">{p.name}</span>
              <span className="text-[11px] text-zinc-400">{ago(p.created)}</span>
            </a>
          ))}
        </div>
        <div className="space-y-2 border-t border-zinc-200 p-3 dark:border-zinc-800">
          {health && (
            <div className="flex flex-wrap gap-1.5 text-[11px]">
              <span className={cx('inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-medium', sandboxBad ? 'bg-red-50 text-red-700 dark:bg-red-950/50 dark:text-red-300' : 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/10 dark:text-emerald-300')}>
                <span className={cx('h-1.5 w-1.5 rounded-full', sandboxBad ? 'bg-red-500' : 'bg-emerald-500')} />{sandboxBad ? 'sandbox off' : 'sandbox ready'}</span>
              <span className={cx('inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 font-medium', noLlm ? 'bg-amber-50 text-amber-800 dark:bg-amber-500/10 dark:text-amber-300' : 'bg-zinc-100 text-zinc-600 dark:bg-zinc-800 dark:text-zinc-300')}>
                {noLlm ? 'no LLM configured' : health.llm.join(' · ')}</span>
            </div>
          )}
          <div className="flex items-center gap-1">
            <Button variant="ghost" size="sm" onClick={toggleTheme} aria-label="Toggle theme">{theme === 'dark' ? Icon.sun : Icon.moon}<span className="text-xs">{theme === 'dark' ? 'Light' : 'Dark'}</span></Button>
            {health?.login_required && <Button variant="ghost" size="sm" className="ml-auto" onClick={async () => { await api.logout().catch(() => {}); onLogout() }}>Sign out</Button>}
          </div>
        </div>
      </aside>
      {nav && <div className="fixed inset-0 z-30 bg-black/30 lg:hidden" onClick={() => setNav(false)} />}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-zinc-200 bg-white/80 px-4 backdrop-blur lg:hidden dark:border-zinc-800 dark:bg-zinc-950/80">
          <button className="rounded-md p-1 text-zinc-500" onClick={() => setNav(true)} aria-label="Open menu">{Icon.menu}</button>
          <span className="font-semibold">Rust Migrator</span>
        </header>
        <main className="min-w-0 flex-1 overflow-auto">
          {(error || sandboxBad || noLlm) && (
            <div className="mx-auto max-w-7xl space-y-2 px-4 pt-4 sm:px-6">
              {sandboxBad && <Alert tone="amber">{health?.sandbox.error}. The sandbox runs and compiles your code safely; migrations cannot start without it.</Alert>}
              {noLlm && <Alert tone="amber">No LLM is configured yet. Add a key in <a className="underline" href="#/settings">Settings</a> (or start Ollama) to run migrations. Assessment works without one.</Alert>}
              {error && <Alert onClose={() => setError('')}>{error}</Alert>}
            </div>
          )}
          {page === 'p' && pid ? <ProjectView key={pid} id={pid} tab={tab} theme={theme} go={go} onError={onError} onChanged={refresh} />
            : page === 'benchmark' ? <Benchmark onError={onError} />
              : page === 'settings' ? <Settings onError={onError} />
                : page === 'new' ? <NewProject theme={theme} onError={onError} onCreated={id => { refresh(); go(`p/${id}`) }} />
                  : <Home projects={projects} go={go} />}
        </main>
      </div>
    </div>
  )
}
