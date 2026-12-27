"use client"

import { useRef } from "react"
import { ArrowDown, ArrowLeft, ArrowRight, ArrowUp, ChevronDown, Clipboard, Copy, CornerDownLeft } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  DropdownMenuSeparator,
  DropdownMenuLabel,
} from "@/components/ui/dropdown-menu"
import { useT } from "@/lib/i18n/provider"
import { TERMINAL_KEYS } from "../lib/terminal-keys"

interface TerminalKeyBarProps {
  disabled?: boolean
  onSend: (sequence: string) => void
  onCopy: () => void
  onPaste: () => void
}

export function TerminalKeyBar({ disabled, onSend, onCopy, onPaste }: TerminalKeyBarProps) {
  const t = useT()
  const previousFocus = useRef<HTMLElement | null>(null)
  const keys = [
    { label: "ESC", sequence: TERMINAL_KEYS.ESC },
    { label: "TAB", sequence: TERMINAL_KEYS.TAB },
    { label: "SPACE", ariaLabel: "Space", sequence: TERMINAL_KEYS.SPACE },
    { label: t("scriptTerminal.arrowUp"), sequence: TERMINAL_KEYS.UP, icon: ArrowUp },
    { label: t("scriptTerminal.arrowDown"), sequence: TERMINAL_KEYS.DOWN, icon: ArrowDown },
    { label: t("scriptTerminal.arrowLeft"), sequence: TERMINAL_KEYS.LEFT, icon: ArrowLeft },
    { label: t("scriptTerminal.arrowRight"), sequence: TERMINAL_KEYS.RIGHT, icon: ArrowRight },
    { label: "Enter", sequence: TERMINAL_KEYS.ENTER, icon: CornerDownLeft },
  ]
  const controls = [
    { label: "Ctrl+C", sequence: TERMINAL_KEYS.CTRL_C, description: t("scriptTerminal.cancelInterrupt") },
    { label: "Ctrl+D", sequence: TERMINAL_KEYS.CTRL_D, description: t("scriptTerminal.endOfInput") },
    { label: "Ctrl+X", sequence: TERMINAL_KEYS.CTRL_X, description: t("scriptTerminal.exitNano") },
    { label: "Ctrl+R", sequence: TERMINAL_KEYS.CTRL_R, description: t("scriptTerminal.searchHistory") },
  ]

  return (
    <div className="flex flex-nowrap shrink-0 items-center justify-center gap-0.5 min-[380px]:gap-1 px-1 py-2 border-t bg-background/95">
      {keys.map(({ label, ariaLabel, sequence, icon: Icon }) => (
        <Button
          key={sequence}
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          aria-label={ariaLabel ?? label}
          onPointerDown={(event) => {
            if (event.button !== 0) return
            event.preventDefault()
            event.stopPropagation()
            onSend(sequence)
          }}
          onClick={(event) => {
            // Keyboard and assistive activation have no preceding pointer press.
            if (event.detail === 0) onSend(sequence)
          }}
          className={`h-8 px-0 text-xs ${sequence === TERMINAL_KEYS.SPACE ? "w-12 shrink-0" : "flex-1 max-w-8"} ${sequence === TERMINAL_KEYS.ENTER
            ? "min-[400px]:flex-none min-[400px]:max-w-none min-[400px]:px-2 bg-blue-600/20 hover:bg-blue-600/30 border-blue-600/50 text-blue-400"
            : "bg-zinc-800 hover:bg-zinc-700 border-zinc-700 text-white"}`}
        >
          {Icon ? <Icon className="h-4 w-4" /> : label}
          {sequence === TERMINAL_KEYS.ENTER && <span className="ml-1 hidden min-[400px]:inline">Enter</span>}
        </Button>
      ))}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="outline"
            size="sm"
            aria-label={`Ctrl · ${t("scriptTerminal.controlSequences")}`}
            className="h-8 shrink-0 gap-1 px-1 min-[380px]:px-2 text-xs bg-zinc-800 hover:bg-zinc-700 border-zinc-700 text-white"
            onPointerDown={() => {
              const active = document.activeElement
              previousFocus.current = active instanceof HTMLElement && active.closest(".xterm") ? active : null
            }}
          >
            Ctrl
            <ChevronDown className="hidden min-[380px]:block h-3 w-3" />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          align="end"
          className="w-56"
          onCloseAutoFocus={(event) => {
            // Radix normally focuses the trigger, stealing the next keystroke from xterm.
            if (previousFocus.current?.isConnected) {
              event.preventDefault()
              previousFocus.current.focus({ preventScroll: true })
            }
            previousFocus.current = null
          }}
        >
          <DropdownMenuLabel className="text-xs text-muted-foreground">{t("scriptTerminal.controlSequences")}</DropdownMenuLabel>
          <DropdownMenuSeparator />
          {controls.map(({ label, sequence, description }) => (
            <DropdownMenuItem key={sequence} disabled={disabled} onSelect={() => onSend(sequence)}>
              <span className="font-mono text-xs mr-2">{label}</span>
              <span className="text-muted-foreground text-xs">{description}</span>
            </DropdownMenuItem>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuLabel className="text-xs text-muted-foreground">{t("scriptTerminal.clipboard")}</DropdownMenuLabel>
          <DropdownMenuItem onSelect={() => { void onCopy() }}>
            <Copy className="h-3.5 w-3.5 mr-2" />
            <span className="text-xs">{t("scriptTerminal.copySelection")}</span>
          </DropdownMenuItem>
          <DropdownMenuItem disabled={disabled} onSelect={() => { void onPaste() }}>
            <Clipboard className="h-3.5 w-3.5 mr-2" />
            <span className="text-xs">{t("scriptTerminal.paste")}</span>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}
