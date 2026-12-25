"use client"

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react"
import { MESSAGE_CATALOG } from "./catalogs"
import {
  DEFAULT_LANGUAGE,
  LANGUAGE_STORAGE_KEY,
  type LanguageCode,
  SUPPORTED_LANGUAGES,
  detectBrowserLanguage,
  isSupportedLanguage,
} from "./languages"

type MessageTree = Record<string, unknown>
type TranslationParams = Record<string, string | number>

interface I18nContextValue {
  language: LanguageCode
  setLanguage: (language: LanguageCode) => void
  t: (key: string, params?: TranslationParams) => string
}

const I18nContext = createContext<I18nContextValue | null>(null)

function getInitialLanguage(): LanguageCode {
  if (typeof window === "undefined") return DEFAULT_LANGUAGE

  try {
    const stored = window.localStorage.getItem(LANGUAGE_STORAGE_KEY)
    if (isSupportedLanguage(stored)) return stored
  } catch {
    // localStorage may be unavailable in private browsing.
  }

  return detectBrowserLanguage()
}

function getMessage(messages: MessageTree, key: string): string | undefined {
  const value = key.split(".").reduce<unknown>((cursor, segment) => {
    if (!cursor || typeof cursor !== "object") return undefined
    return (cursor as Record<string, unknown>)[segment]
  }, messages)

  return typeof value === "string" ? value : undefined
}

function interpolate(template: string, params?: TranslationParams): string {
  if (!params) return template

  return template.replace(/\{(\w+)\}/g, (match, name) => {
    const value = params[name]
    return value === undefined ? match : String(value)
  })
}

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const [language, setLanguageState] = useState<LanguageCode>(DEFAULT_LANGUAGE)
  const [isHydrated, setIsHydrated] = useState(false)

  useEffect(() => {
    setLanguageState(getInitialLanguage())
    setIsHydrated(true)
  }, [])

  useEffect(() => {
    if (!isHydrated) return

    document.documentElement.lang = language
    try {
      window.localStorage.setItem(LANGUAGE_STORAGE_KEY, language)
    } catch {
      // Best-effort; the in-memory language still works for this session.
    }
  }, [isHydrated, language])

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === LANGUAGE_STORAGE_KEY && isSupportedLanguage(event.newValue)) {
        setLanguageState(event.newValue)
      }
    }

    window.addEventListener("storage", onStorage)
    return () => window.removeEventListener("storage", onStorage)
  }, [])

  const setLanguage = useCallback((nextLanguage: LanguageCode) => {
    setLanguageState(nextLanguage)
  }, [])

  const t = useCallback(
    (key: string, params?: TranslationParams) => {
      const localized = getMessage(MESSAGE_CATALOG[language], key)
      const fallback = getMessage(MESSAGE_CATALOG.en, key)
      return interpolate(localized ?? fallback ?? key, params)
    },
    [language],
  )

  const value = useMemo<I18nContextValue>(() => ({ language, setLanguage, t }), [language, setLanguage, t])

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useI18n() {
  const context = useContext(I18nContext)
  if (!context) {
    throw new Error("useI18n must be used within I18nProvider")
  }
  return context
}

export function useT() {
  return useI18n().t
}

const countRules = new Map<LanguageCode, Intl.PluralRules>()

function selectCountKey(
  language: LanguageCode,
  count: number,
  keys: { one: string; few: string; other: string; base?: string },
): string {
  let rules = countRules.get(language)
  if (!rules) {
    rules = new Intl.PluralRules(language)
    countRules.set(language, rules)
  }

  const category = rules.select(count)
  const key = category === "one" ? keys.one : category === "few" ? keys.few : keys.other
  const messages = MESSAGE_CATALOG[language]
  if (getMessage(messages, key)) return key
  if (keys.base && getMessage(messages, keys.base)) return keys.base
  // Prefer the local generic plural for a missing few form. If the label
  // is untranslated, the provider uses English, where only 1 is singular.
  return count === 1 ? keys.one : keys.other
}

export function getCountFormKey(language: LanguageCode, key: string, count: number): string {
  // "Many" is the existing catalog suffix for the remaining integer counts.
  return selectCountKey(language, count, {
    one: `${key}One`,
    few: `${key}Few`,
    other: `${key}Many`,
    base: key,
  })
}

export function getDiskCountKey(language: LanguageCode, scope: "overview" | "storage", count: number): string {
  return selectCountKey(language, count, {
    one: `${scope}.diskSingular`,
    few: `${scope}.diskFew`,
    other: `${scope}.diskPlural`,
  })
}

export { SUPPORTED_LANGUAGES }
