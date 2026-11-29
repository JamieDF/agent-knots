/** Remark plugin: autolink task IDs (T-YYYY-MM-DD-HHMMSS-xxxx[-project],
 * see new_task_id in src/agent_knots/task/models.py) appearing as plain
 * text anywhere Markdown is rendered — agent threads, lead chat, task
 * descriptions and progress entries — into a link to that task's detail
 * view (/tasks/:id). Text inside code spans/blocks and existing links
 * is left alone: we only rewrite `text` nodes and skip subtrees under
 * code/inlineCode/link. */

// Base shape from new_task_id(): T-<date>-<time>-<4 hex>, plus an
// optional `-<project-id>` suffix (itself a slug, e.g. "-palette").
// The negative lookahead keeps a trailing "-" out of a non-match, and
// splitText below trims trailing punctuation like a sentence period.
const TASK_ID_RE = /T-\d{4}-\d{2}-\d{2}-\d{6}-[0-9a-f]{4}(?!-)[-\w-]*/g

const SKIP_TYPES = new Set(['code', 'inlineCode', 'link'])

interface Node {
  type: string
  value?: string
  url?: string
  data?: unknown
  children?: Node[]
}

export function remarkTaskLinks() {
  // A remark plugin is a function returning a transformer. We walk the
  // mdast ourselves rather than depend on unist-util-visit directly.
  return (tree: unknown) => {
    walk(tree as Node)
  }
}

function walk(node: Node): void {
  const children = node.children
  if (!children) return
  for (let i = 0; i < children.length; i++) {
    const child = children[i]
    if (child.type === 'text') {
      const repl = splitText(child)
      if (repl) {
        children.splice(i, 1, ...repl)
        i += repl.length - 1
      }
    } else if (!SKIP_TYPES.has(child.type)) {
      walk(child)
    }
  }
}

function splitText(node: Node): Node[] | null {
  const text = node.value ?? ''
  TASK_ID_RE.lastIndex = 0
  if (!TASK_ID_RE.test(text)) return null
  TASK_ID_RE.lastIndex = 0
  const out: Node[] = []
  let last = 0
  let m: RegExpExecArray | null
  while ((m = TASK_ID_RE.exec(text))) {
    const id = m[0].replace(/[-_.:,;)]+$/, '') // don't eat trailing punctuation
    if (!id) continue
    if (m.index > last) out.push({ type: 'text', value: text.slice(last, m.index) })
    out.push({
      type: 'link',
      url: `/tasks/${id}`,
      data: {
        // Marks this as an in-app link: the `a` override in
        // components/Markdown.tsx navigates via react-router instead of
        // a full page load.
        hProperties: { 'data-ak-internal': 'true' },
      },
      children: [{ type: 'text', value: id }],
    })
    last = m.index + id.length
    if (TASK_ID_RE.lastIndex === m.index) TASK_ID_RE.lastIndex++
  }
  if (last < text.length) out.push({ type: 'text', value: text.slice(last) })
  return out
}
