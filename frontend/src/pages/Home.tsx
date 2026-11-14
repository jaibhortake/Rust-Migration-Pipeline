import type { ProjectSummary } from '../api'
import { Button, cx, Icon, statusMeta } from '../components/ui'
import { ago } from '../hooks'

const STEPS = [
  { n: 1, title: 'Assess', text: 'Upload code. Within seconds, without any AI, you get the dependency graph, risky constructs, an effort estimate and a readiness verdict.' },
  { n: 2, title: 'Review the plan', text: 'See how every class, library and type will be mapped to Rust. Edit any decision: the same contract guides every file.' },
  { n: 3, title: 'Migrate', text: 'Modules are translated in dependency order, function by function, each one compiled and checked before the next.' },
  { n: 4, title: 'Verify', text: 'The Rust runs against the real original on generated inputs, with coverage and undefined-behaviour checks. You get evidence, not just code.' },
]

export default function Home({ projects, go }: { projects: ProjectSummary[] | null; go: (p: string) => void }) {
  return (
    <div className="mx-auto max-w-6xl space-y-8 p-4 sm:p-8">
      <section className="relative overflow-hidden rounded-2xl border border-brand-200/60 bg-gradient-to-br from-brand-50 via-white to-white p-7 animate-slide-up dark:border-brand-500/20 dark:from-brand-500/10 dark:via-zinc-900 dark:to-zinc-900">
        <h1 className="max-w-2xl text-3xl font-semibold tracking-tight">Migrate C++ and Python to Rust, with evidence that it still behaves the same.</h1>
        <p className="mt-3 max-w-2xl text-zinc-600 dark:text-zinc-400">
          Not a one-shot prompt: the tool analyses your code first, plans the mapping like a migration team would, translates piece by piece, and checks the result by running both programs.
        </p>
        <div className="mt-5 flex flex-wrap gap-3">
          <Button variant="primary" size="lg" onClick={() => go('new')}>{Icon.plus}Start a migration</Button>
          <Button size="lg" onClick={() => go('benchmark')}>See measured results</Button>
        </div>
      </section>

      <section>
        <h2 className="mb-3 text-sm font-semibold tracking-wide text-zinc-500 uppercase">How it works</h2>
        <ol className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {STEPS.map(s => (
            <li key={s.n} className="rounded-xl border border-zinc-200 bg-white p-4 shadow-sm dark:border-zinc-800 dark:bg-zinc-900/60">
              <div className="flex items-center gap-2"><span className="grid h-6 w-6 place-items-center rounded-full bg-brand-600 text-xs font-semibold text-white">{s.n}</span><span className="font-medium">{s.title}</span></div>
              <p className="mt-2 text-sm text-zinc-600 dark:text-zinc-400">{s.text}</p>
            </li>
          ))}
        </ol>
      </section>

      <section>
        <div className="mb-3 flex items-center"><h2 className="text-sm font-semibold tracking-wide text-zinc-500 uppercase">Your projects</h2></div>
        {projects === null ? (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">{[0, 1, 2].map(i => <div key={i} className="skeleton h-28" />)}</div>
        ) : projects.length === 0 ? (
          <div className="rounded-xl border border-dashed border-zinc-300 p-10 text-center dark:border-zinc-700">
            <p className="font-medium">No projects yet</p>
            <p className="mt-1 text-sm text-zinc-500">Try one of the bundled examples: a multi-file C++ shapes project is a good first run.</p>
            <Button variant="primary" className="mt-4" onClick={() => go('new')}>New migration</Button>
          </div>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {projects.map(p => (
              <a key={p.id} href={`#/p/${p.id}`} className="group rounded-xl border border-zinc-200 bg-white p-4 shadow-sm transition-all hover:-translate-y-0.5 hover:border-brand-300 hover:shadow-md animate-slide-up dark:border-zinc-800 dark:bg-zinc-900/60">
                <div className="flex items-center gap-2"><span className={cx('h-2 w-2 rounded-full', statusMeta[p.status]?.dot)} /><span className="truncate font-medium">{p.name}</span></div>
                <div className="mt-2 text-sm text-zinc-500">{p.language === 'cpp' ? 'C++' : 'Python'} · {p.loc} lines</div>
                <div className="mt-3 flex items-center justify-between text-xs"><span className="text-zinc-500">{statusMeta[p.status]?.label}</span><span className="text-zinc-400">{ago(p.created)}</span></div>
              </a>
            ))}
          </div>
        )}
      </section>
    </div>
  )
}
