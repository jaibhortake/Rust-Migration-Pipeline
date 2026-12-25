import type { DiffEditorProps, EditorProps } from '@monaco-editor/react'
import { lazy, Suspense } from 'react'

const LazyEditor = lazy(() => import('./monaco'))
const LazyDiff = lazy(() => import('./monaco').then(m => ({ default: m.DiffEditor })))
const wait = <div className="skeleton h-full w-full" />

// The wrapper disposes the two models before the widget that shows them, which throws. Fixed paths let them be reused instead.
const models = { originalModelPath: 'original', modifiedModelPath: 'modified', keepCurrentOriginalModel: true, keepCurrentModifiedModel: true }

/** The editor is several megabytes, so it is only loaded on the pages that show code. */
export const Editor = (p: EditorProps) => <Suspense fallback={wait}><LazyEditor {...p} /></Suspense>
export const DiffEditor = (p: DiffEditorProps) => <Suspense fallback={wait}><LazyDiff {...p} {...models} /></Suspense>
