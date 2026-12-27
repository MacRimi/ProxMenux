import { copyTerminalSelection, pasteFromClipboard } from "./terminal-clipboard"

// Use the application cursor sequences expected by terminal menus.
export const TERMINAL_KEYS = {
  ESC: "\x1b",
  TAB: "\t",
  SPACE: "\x20",
  UP: "\x1bOA",
  DOWN: "\x1bOB",
  LEFT: "\x1bOD",
  RIGHT: "\x1bOC",
  ENTER: "\r",
  CTRL_C: "\x03",
  CTRL_D: "\x04",
  CTRL_X: "\x18",
  CTRL_R: "\x12",
} as const

type ActiveTerminal = NonNullable<Parameters<typeof copyTerminalSelection>[0]> & {
  modes?: { applicationCursorKeysMode: boolean }
}

export function terminalKeyActions(
  getSocket: () => WebSocket | null | undefined,
  getTerminal: () => ActiveTerminal | null | undefined,
) {
  return {
    onSend(sequence: string) {
      const socket = getSocket()
      if (socket?.readyState !== WebSocket.OPEN) return
      // Match a physical arrow key in xterm. Some guests (TERM=linux)
      // run dialog without enabling application cursor mode (DECCKM).
      if (/^\x1bO[ABCD]$/.test(sequence) && getTerminal()?.modes?.applicationCursorKeysMode === false) {
        socket.send("\x1b[" + sequence[2])
      } else {
        socket.send(sequence)
      }
    },
    onCopy: () => copyTerminalSelection(getTerminal()),
    onPaste() {
      const socket = getSocket()
      if (socket?.readyState !== WebSocket.OPEN) return
      // The async clipboard prompt can outlive a reconnect or a tab change.
      return pasteFromClipboard(text => {
        if (socket === getSocket() && socket.readyState === WebSocket.OPEN) socket.send(text)
      })
    },
  }
}
