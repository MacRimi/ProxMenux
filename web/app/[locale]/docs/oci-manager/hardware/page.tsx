import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.ociManager.hardware"
const PAGE = "/docs/oci-manager/hardware"

const LINKS = {
  nvidiaLink: "/docs/hardware/nvidia-host",
  auditLink: "/docs/monitor/audit-report/changes",
  toolkitLink: "https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html",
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
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={9} links={LINKS} />
}
