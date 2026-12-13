import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.monitor.auditReport"
const LINKS = {
  healthLink: "/docs/monitor/health-monitor",
}
const PAGE = "/docs/monitor/audit-report"

export async function generateMetadata({ params }: { params: Promise<{ locale: string }> }): Promise<Metadata> {
  const { locale } = await params
  const url = `https://proxmenux.com/${locale}${PAGE}`
  const t = await getTranslations({ locale, namespace: `${NAMESPACE}.meta` })
  return {
    title: t("title"),
    description: t("description"),
    alternates: { canonical: url },
    openGraph: { title: t("title"), description: t("description"), type: "article", url },
  }
}

export default async function Page({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={3} links={LINKS} />
}
