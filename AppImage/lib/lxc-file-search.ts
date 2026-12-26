// Search only the preview already in the browser. Keep offsets in the original
// line so Unicode case folding never shifts the highlighted text.
export function searchPreview(text: string, query: string) {
  const pattern = query ? new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu") : null
  let count = 0
  const rows = text ? text.split("\n").map((line, i) => {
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
