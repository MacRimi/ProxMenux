import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.monitor.dashboard.catalog"
const PAGE = "/docs/monitor/dashboard/catalog"

const LINKS = {
  accessLink: "/docs/monitor/access-auth#users-profiles",
  ociLink: "/docs/oci-manager",
  ociModesLink: "/docs/oci-manager#where",
  stacksLink: "/docs/oci-manager/stacks",
  ociMonitorLink: "/docs/oci-manager/monitor",
  lxcLink: "/docs/create-vm/lxc",
  createVmLink: "/docs/create-vm",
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
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={8} links={LINKS} />
}
