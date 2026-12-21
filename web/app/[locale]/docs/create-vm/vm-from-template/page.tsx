import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.createVm.vmFromTemplate"
const PAGE = "/docs/create-vm/vm-from-template"

const LINKS = {
  vmsLxcsLink: "/docs/monitor/dashboard/vms-lxcs",
  catalogLink: "/docs/monitor/dashboard/catalog",
  accessLink: "/docs/monitor/access-auth#users-profiles",
  cloudImageLink: "/docs/create-vm/cloud-image",
  windowsLink: "/docs/create-vm/system-windows",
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
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={10} links={LINKS} />
}
