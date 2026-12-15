import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.monitor.plugins"
const PAGE = "/docs/monitor/plugins"

const LINKS = {
  catalogLink: "/docs/monitor/dashboard/catalog",
  accessLink: "/docs/monitor/access-auth#users-profiles",
  httpsLink: "/docs/monitor/access-auth#https",
  easyzfsLink: "https://easyzfs.cloudless.club",
  proxdnxLink: "https://github.com/macedot/ProxDnx",
  aoostarLink: "https://github.com/phyrexia/aoostar-lcd-cards",
  siluxLink: "https://github.com/rcv11x/silux",
  readmeLink: "https://github.com/MacRimi/ProxMenux/blob/main/plugins/README.md",
}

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
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={13} links={LINKS} />
}
