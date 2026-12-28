"use client"

import { useEffect, useState } from "react"

const STORAGE_KEY = "proxmenux-always-show-terminal-keys"
const CHANGE_EVENT = "proxmenux-always-show-terminal-keys-changed"

function savePreference(enabled: boolean): boolean {
  try {
    window.localStorage.setItem(STORAGE_KEY, String(enabled))
  } catch {
    return false
  }
  window.dispatchEvent(new CustomEvent(CHANGE_EVENT))
  return true
}

// Like the storage display preference, this applies to the current browser.
export function useAlwaysShowTerminalKeys(): [boolean, (enabled: boolean) => boolean] {
  const [enabled, setEnabled] = useState(false)
  useEffect(() => {
    const read = () => {
      try {
        setEnabled(window.localStorage.getItem(STORAGE_KEY) === "true")
      } catch {
        setEnabled(false)
      }
    }
    const onStorage = (event: StorageEvent) => {
      if (event.key === STORAGE_KEY || event.key === null) read()
    }
    read()
    window.addEventListener(CHANGE_EVENT, read)
    window.addEventListener("storage", onStorage)
    return () => {
      window.removeEventListener(CHANGE_EVENT, read)
      window.removeEventListener("storage", onStorage)
    }
  }, [])
  return [enabled, savePreference]
}

export function useTerminalDevice() {
  const [alwaysShow] = useAlwaysShowTerminalKeys()
  const [isMobile, setIsMobile] = useState(false)
  const [isTablet, setIsTablet] = useState(false)

  useEffect(() => {
    const updateDevice = () => {
      const width = window.innerWidth
      const touch = "ontouchstart" in window || navigator.maxTouchPoints > 0
      setIsMobile(width < 768)
      setIsTablet(touch && width >= 768 && width <= 1366)
    }
    updateDevice()
    window.addEventListener("resize", updateDevice)
    return () => window.removeEventListener("resize", updateDevice)
  }, [])

  return { isMobile, isTablet, showKeyBar: alwaysShow || isMobile || isTablet }
}
