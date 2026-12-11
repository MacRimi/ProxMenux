import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.createVm.cloudImage"
const URL = "https://proxmenux.com/docs/create-vm/cloud-image"

const LINKS = {
  vmsLxcsLink: "/docs/monitor/dashboard/vms-lxcs",
  catalogLink: "/docs/monitor/dashboard/catalog",
  accessLink: "/docs/monitor/access-auth#users-profiles",
  systemLinuxLink: "/docs/create-vm/system-linux",
  gpuLink: "/docs/hardware/gpu-vm-passthrough",
}

export async function generateMetadata({ params }: { params: Promise<{ locale: string }> }): Promise<Metadata> {
  const { locale } = await params
  const t = await getTranslations({ locale, namespace: `${NAMESPACE}.meta` })
  return {
    title: t("title"),
    description: t("description"),
    alternates: { canonical: URL },
    openGraph: { title: t("title"), description: t("description"), type: "article", url: URL },
  }
}

export default async function Page({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={12} links={LINKS} />
}
