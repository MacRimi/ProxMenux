// Classify the host terminal output after `pct enter <id>` to know when the
// container shell is ready, or whether the host prompt came back instead.

export type LxcEnterState =
  | { kind: "pending" }
  | { kind: "entering"; hasOutput: boolean }
  | { kind: "inside"; bracketPrompt: boolean }
  | { kind: "host"; reason: string }

const PCT_ENTER_ECHO = /pct enter (\d+)\r?\n/

// CSI (including private modes such as bracketed paste), OSC titles and
// other two-byte escapes; none of them are part of the visible prompt.
export function stripTerminalCodes(text: string): string {
  return text
    .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")
    .replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "")
    .replace(/\x1b[@-Z\\-_]/g, "")
}

// Text shown on a line after the last carriage return.
function visibleLine(line: string): string {
  const parts = line.split("\r")
  return parts[parts.length - 1]
}

function promptHost(line: string): string | null {
  const match = line.match(/@([\p{L}\p{N}._-]+)/u)
  return match ? match[1] : null
}

export function classifyLxcEnter(rawBuffer: string): LxcEnterState {
  const clean = stripTerminalCodes(rawBuffer)
  const echo = clean.match(PCT_ENTER_ECHO)
  if (!echo || echo.index === undefined) return { kind: "pending" }

  const beforeEcho = clean.substring(0, echo.index)
  const hostPrompt = visibleLine(beforeEcho.split(/\r?\n/).pop() || "").trim()
  const hostName = promptHost(hostPrompt)

  const afterEcho = clean.substring(echo.index + echo[0].length)
  const lines = afterEcho.split(/\r?\n/)
  const lastLine = visibleLine(lines[lines.length - 1])
  if (!/[#$] ?$/.test(lastLine)) {
    return { kind: "entering", hasOutput: afterEcho.trim() !== "" }
  }

  const candidate = lastLine.trim()
  const lineHost = promptHost(candidate)
  const isHostPrompt =
    (hostPrompt !== "" && candidate === hostPrompt) ||
    (hostName !== null && lineHost === hostName)

  if (isHostPrompt) {
    const reason = lines.slice(0, -1)
      .map((line) => visibleLine(line).trim()).filter(Boolean).join("\r\n")
    return { kind: "host", reason }
  }

  return {
    kind: "inside",
    bracketPrompt: /\[[^\]]+@[^\]]+\s+[^\]]*\][#$]/.test(afterEcho),
  }
}

// Output after the echoed `pct enter` line, with its escape codes intact.
export function outputAfterPctEnter(rawBuffer: string): string {
  const echo = rawBuffer.match(PCT_ENTER_ECHO)
  if (echo && echo.index !== undefined) {
    return rawBuffer.substring(echo.index + echo[0].length)
  }
  const clean = stripTerminalCodes(rawBuffer)
  const cleanEcho = clean.match(PCT_ENTER_ECHO)
  return cleanEcho && cleanEcho.index !== undefined
    ? clean.substring(cleanEcho.index + cleanEcho[0].length)
    : ""
}

// Last raw line of the container output, i.e. the prompt to display, with
// trailing escapes (such as the ash cursor position query) kept for xterm.
export function lastOutputLine(output: string): string {
  return output.substring(output.lastIndexOf("\n") + 1)
}
