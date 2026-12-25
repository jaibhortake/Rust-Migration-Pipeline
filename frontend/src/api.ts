export type Lang = 'cpp' | 'python'
export type JobStatus = 'running' | 'equivalent' | 'partial' | 'compile_failed' | 'failed' | 'interrupted' | 'cancelled'
export type ProjectStatus = JobStatus | 'new'
export type Severity = 'high' | 'medium' | 'low'

export interface ProjectSummary { id: string; name: string; language: Lang; created: number; loc: number; status: ProjectStatus }

export interface Unit {
  id: string; files: string[]; is_entry: boolean; deps: string[]; external: string[]
  loc: number; complexity: number; classes: number; functions: number; risk_score: number; difficulty: number; manual_hours: number
}
export interface Risk { rule: string; severity: Severity; title: string; file: string; line: number; why: string; strategy: string }
export interface Assessment {
  language: Lang
  summary: {
    files: number; loc: number; units: number; classes: number; functions: number
    risks: Record<Severity, number>; manual_hours: number; library_coverage: number
    readiness: 'easy' | 'moderate' | 'hard' | 'blocked'; verdict: string; blockers: string[]; unsupported: string[]; single_function: boolean
    reads_stdin?: boolean; reads_args?: boolean; uses_files?: boolean; library?: boolean; warnings?: string[]
    manifest?: { requirements?: string[]; cmake?: { std: number | null; selected_target: string | null; targets: string[]; include_dirs: string[]; packages: string[] } }
  }
  graph: { units: Record<string, { id: string; files: string[]; is_entry: boolean; deps: string[] }>; order: string[][]; entry: string | null; cycles: string[][] }
  units: Unit[]
  risks: Risk[]
}
export interface TypeMapping { source: string; target: string; note: string; count: number }
export interface LibMapping { source: string; target: string; kind: 'std' | 'crate' | 'manual' | 'unsupported'; crates: string[]; confidence: string; note: string; used_in: string[] }
export interface ClassMapping {
  name: string; file: string; line: number; source_kind: string; strategy: string; target: string
  trait_impls: string[]; members: string[]; rationale: string; notes: string
}
export interface Mappings { types: TypeMapping[]; libraries: LibMapping[]; classes: ClassMapping[] }
export interface JobRef { id: string; status: JobStatus; created: number }
export interface Project {
  id: string; name: string; language: Lang; files: Record<string, string>; assessment: Assessment; mappings: Mappings
  created: number; jobs: JobRef[]; strategies: string[]
  enrichment: Enrichment; enriching: { done: number; total: number } | null
}
export interface GraphNode { id: string; kind: string; name: string; module?: string; owner?: string; file?: string; line?: number; risks?: string[] }
export interface Graph { nodes: GraphNode[]; edges: { from: string; rel: string; to: string; inferred?: boolean }[] }
export interface EnrichmentEntry {
  source: string; target: string; uses: string[]; tasks: string[]; origin: 'model' | 'human' | 'structure'; note?: string
  flow: { source_node: string; target_node: string; relationship: string }[]
  decision?: { question: string; options: string[]; default: string; choice?: string }
}
export interface Enrichment {
  nodes?: Record<string, EnrichmentEntry>
  stats?: { units?: number; described?: number; from_structure?: number; unsupported_claims_removed?: number; problem?: string }
}
export interface Plan {
  epics: { id: string; title: string; why: string; owner: string; estimate_hours: number; status: string; stories: {
    id: string; module: string; title: string; description: string; affects: string[]; acceptance: string[]; estimate_hours: number; status: string
    tasks: { id: string; title: string; steps: string[]; hazards: string[]; status: string }[]
  }[] }[]
  bugs: { title: string; detail: string; severity: string }[]
  totals: { epics: number; stories: number; tasks: number; hours: number }
}
export interface SignOff { decision: 'approved' | 'changes requested'; reviewer: string; note: string; date?: string }
export interface MappedUnit { id: string; kind: string; name: string; file: string; line: number }

export interface PipelineEvent { stage: string; status: string; [k: string]: unknown }
export interface Failure { stdin: string; expected: string; actual: string; minimized?: string }
export interface Quality {
  score: number; loc: number; unsafe: number; unwraps: number; clones: number; shared_mutability: number
  clippy_warnings: number; clippy_by_lint: Record<string, number>; rustfmt_changed_lines: number | null
  warnings: { lint: string; message: string; file: string; line: number }[]
}
export interface JobResult {
  status: Exclude<JobStatus, 'running'>; confidence: 'high' | 'medium' | 'low' | 'none'; message: string
  files: Record<string, string>; original_files: Record<string, string>
  modules: { id: string; files: string[]; rust: string; status: string; fixes: number }[]
  evidence: {
    tests_total: number; tests_passed: number; numeric_matches: number; line_coverage: number | null; branch_coverage: number | null
    inputs_by_origin: Record<string, number>; flaky_dropped: number; uncovered: Record<string, number[]>; no_input?: boolean; whitespace_matches?: number; rejected?: number; error_exits?: number
  }
  failures: Failure[]; quality: Quality | null
  performance: { original_s: number; rust_s: number; ratio: number | null; note: string }
  attempts: { module_fixes: number; verify_rounds: number; refine_accepted: boolean }
  usage: { calls: number; cached: number; prompt_tokens: number; completion_tokens: number; providers: string[] }
  tests: { stdin: string; expected: string; origin: string; args?: string[]; files?: Record<string, string>; expected_files?: Record<string, string>; exit?: { code: number; stderr?: string; crash?: string } }[]
  mutation?: { planted: number; caught_first: number; caught: number; added_tests: number; real_bugs: number; missed: { path: string; line: number; kind: string; was: string; now: string }[] } | null
  library?: boolean; unfinished?: number; skills?: string[]
  conformance?: { mapped: number; total: number; missing: MappedUnit[]; moved: MappedUnit[] } | null
  sandbox: string; seconds: number
  explanation?: { title: string; detail: string; next_steps: string[] }
  items?: Record<string, { id: string; kind: string; status: string; fixes: number; note: string }[]>
  ub?: { inputs: number; examples: { stdin: string; report: string }[]; checked: boolean }
  bridges?: Bridge[]
  contract?: { rows: ContractRow[]; followed: number; total: number }
  unit?: UnitLevel | null
}
export interface Bridge {
  unit: string; status: 'verified' | 'mismatch' | 'build_failed' | 'skipped'; reason?: string
  tests_passed?: number; tests_total?: number; files: Record<string, string>; failures?: Failure[]
}
export interface ProviderInfo { id: string; label: string; configured: boolean; model: string; env: string; detail: string }
export interface SettingsView {
  providers: ProviderInfo[]; order: string[]; active: string[]; cheap_llm: string; login_required: boolean
  features: Record<string, boolean>; limits: Record<string, number | string>
}
export interface ContractRow { kind: 'class' | 'library'; name: string; strategy: string; expected: string; followed: boolean; where: string | null; detail: string }
export interface UnitLevel {
  status: 'equivalent' | 'partial' | 'skipped'; reason?: string; functions: string[]; tests_total: number; tests_passed: number
  line_coverage: number | null; coverage_gain: number | null; failures: Failure[]
}
export interface Job { id: string; project_id: string; status: JobStatus; events: PipelineEvent[]; result: JobResult | null; resumable?: boolean; signoff?: SignOff | null }
export interface Example { name: string; language: Lang; kind: 'file' | 'project'; files: Record<string, string> }
export interface Health { ok: boolean; llm: string[]; login_required: boolean; sandbox: { mode: string; ready: boolean; error?: string; warning?: string } }

export interface BenchRow {
  name: string; language: Lang; kind: string; loc: number
  ablations?: Record<string, { status: string; tests_passed: number; tests_total: number }>
  pipeline: { status: string; tests_passed: number; tests_total: number; line_coverage: number | null; quality: number | null; seconds: number; llm_calls: number }
  baseline: { status: string; tests_passed: number; tests_total: number }
}
export interface BenchTotals {
  programs?: number; pipeline_equivalent?: number; baseline_equivalent?: number
  mean_line_coverage?: number | null; mean_quality?: number | null; mean_llm_calls?: number | null
  ablations?: Record<string, { equivalent: number; mean_line_coverage: number | null; mean_quality: number | null }>
}
export interface Benchmark { available: boolean; generated?: string; model?: string; configs?: string[]; rows?: BenchRow[]; totals?: BenchTotals }

export class Unauthorized extends Error {}
export class ApiError extends Error {}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch('/api' + path, {
    credentials: 'same-origin',
    ...init,
    headers: init?.body instanceof FormData ? init.headers : { 'Content-Type': 'application/json', ...init?.headers },
  })
  if (r.status === 401) throw new Unauthorized()
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try { const j = await r.json(); if (j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail) } catch { /* not json */ }
    throw new ApiError(msg)
  }
  return r.json() as Promise<T>
}

export const api = {
  login: (username: string, password: string) => req('/login', { method: 'POST', body: JSON.stringify({ username, password }) }),
  logout: () => req('/logout', { method: 'POST' }),
  me: () => req<{ user: string }>('/me'),
  health: () => req<Health>('/health'),
  settings: () => req<SettingsView>('/settings'),
  testProvider: (provider: string) => req<{ ok: boolean; reply?: string; error?: string }>('/settings/test', { method: 'POST', body: JSON.stringify({ provider }) }),
  projects: () => req<ProjectSummary[]>('/projects'),
  project: (id: string) => req<Project>('/projects/' + id),
  create: (name: string, language: Lang, files: Record<string, string>) =>
    req<{ id: string }>('/projects', { method: 'POST', body: JSON.stringify({ name, language, files }) }),
  upload: (name: string, files: File[]) => {
    const fd = new FormData()
    files.forEach(f => fd.append('files', f, (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name))
    fd.append('name', name)
    return req<{ id: string }>('/projects/upload', { method: 'POST', body: fd })
  },
  remove: (id: string) => req('/projects/' + id, { method: 'DELETE' }),
  saveMappings: (id: string, m: Mappings) => req('/projects/' + id + '/mappings', { method: 'PUT', body: JSON.stringify(m) }),
  resetMappings: (id: string) => req<Mappings>('/projects/' + id + '/reset-mappings', { method: 'POST' }),
  migrate: (id: string, resume?: string) => req<{ id: string }>('/projects/' + id + '/migrate' + (resume ? `?resume=${resume}` : ''), { method: 'POST' }),
  job: (id: string) => req<Job>('/jobs/' + id),
  cancel: (id: string) => req(`/jobs/${id}/cancel`, { method: 'POST' }),
  signOff: (id: string, s: SignOff) => req<SignOff>(`/jobs/${id}/signoff`, { method: 'POST', body: JSON.stringify(s) }),
  graph: (id: string) => req<Graph>(`/projects/${id}/graph`),
  impact: (id: string, node: string) => req<{ affects: string[] }>(`/projects/${id}/impact?node=${encodeURIComponent(node)}`),
  enrich: (id: string, force: boolean) => req(`/projects/${id}/enrich?force=${force}`, { method: 'POST' }),
  editEnrichment: (id: string, node: string, body: { source?: string; target?: string; choice?: string }) =>
    req(`/projects/${id}/enrichment/${encodeURIComponent(node)}`, { method: 'PATCH', body: JSON.stringify(body) }),
  plan: (id: string) => req<Plan>(`/projects/${id}/plan`),
  examples: () => req<Example[]>('/examples'),
  benchmark: () => req<Benchmark>('/benchmark'),
}

export function openWs(id: string) {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  return new WebSocket(`${proto}://${location.host}/api/jobs/${id}/ws`)
}
