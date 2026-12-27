// Search only the preview already in the browser. Keep offsets in the original
// line so Unicode case folding never shifts the highlighted text.
export function searchPreview(text: string, query: string, include?: (index: number) => boolean) {
  const pattern = query ? new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu") : null
  let count = 0
  const rows = text ? text.split("\n").flatMap((line, i) => {
    if (include && !include(i)) return []
    const first = count
    const offsets = pattern ? Array.from(line.matchAll(pattern), match => match.index) : []
    count += offsets.length
    return { number: i + 1, line, first, offsets }
  }) : []
  return { rows, count }
}

export type FileTabs = { opened: string[], active: string }

// Closing a tab and losing a file on refresh should select the same neighbour.
export function keepTabs(tabs: FileTabs, keep: (key: string) => boolean): FileTabs {
  const opened = tabs.opened.filter(keep)
  return { opened, active: opened.includes(tabs.active) ? tabs.active : opened[opened.length - 1] ?? "" }
}

// Limit decoration to one prefix or one tone per line. All text is still
// rendered by React, including markup and terminal-like input from the guest.
export function previewTone(line: string, log: boolean) {
  if (log) {
    // Match common log levels as hints, not a diagnosis of guest health.
    const level = line.match(/\b(error|err|fatal|panic|crit(?:ical)?|exception|warn(?:ing)?|notice|info|debug)\b/i)
    if (level) {
      if (/^(warn|warning)$/i.test(level[0])) return "warning"
      if (/^(info|notice)$/i.test(level[0])) return "info"
      if (/^debug$/i.test(level[0])) return "muted"
      return "error"
    }
  } else if (/^\s*[#;]/.test(line)) return "muted"
  return "plain"
}

export function previewPrefix(key: string, line: string) {
  if (key === "os") return line.match(/^\s*[A-Za-z_]\w*(?==)/)?.[0]
  if (key === "hosts") return line.match(/^\s*[\da-f.:]+(?=\s)/i)?.[0]
  if (key === "resolvers") return line.match(/^\s*(?:nameserver|domain|search|sortlist|options)\b/)?.[0]
  if (key === "apt") return line.match(/^[A-Za-z-]+:/)?.[0]
}

// Unlike the preview filter, the editor uses exact, non-overlapping matches.
export function copyMatches(text: string, find: string) {
  const offsets: number[] = []
  if (find) {
    for (let at = text.indexOf(find); at !== -1; at = text.indexOf(find, at + find.length)) offsets.push(at)
  }
  return offsets
}

// After replacing one match, continue from the replaced text so a replacement
// that contains the search text is not selected again.
export function stepMatch(matches: number[], current: number, step: number, replaced?: [number, number]) {
  const count = matches.length
  if (!count) return -1
  if (current >= 0) return (current + step + count) % count
  if (replaced) {
    let index = step > 0 ? matches.findIndex(at => at >= replaced[1]) : -1
    if (step < 0) for (let i = count - 1; i >= 0 && index < 0; i--) if (matches[i] < replaced[0]) index = i
    if (index >= 0) return index
  }
  return step < 0 ? count - 1 : 0
}

// Literal, case-sensitive replacement. Reject excessive expansion before
// building the result (one character may occur 65,536 times).
export function replaceInCopy(text: string, find: string, replacement: string, at?: number) {
  if (!find || find === replacement) return text
  if (at !== undefined) {
    if (at < 0 || !text.startsWith(find, at)) return text
    if (text.length - find.length + replacement.length > 65536) return null
    return text.slice(0, at) + replacement + text.slice(at + find.length)
  }
  const parts = text.split(find)
  const size = text.length + (parts.length - 1) * (replacement.length - find.length)
  return size > 65536 ? null : parts.join(replacement)
}
