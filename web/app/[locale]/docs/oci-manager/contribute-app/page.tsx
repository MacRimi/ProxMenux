import type { Metadata } from "next"
import { getTranslations } from "next-intl/server"
import { DocPage } from "@/components/docs/DocBlocks"

const NAMESPACE = "docs.ociManager.contributeApp"
const PAGE = "/docs/oci-manager/contribute-app"

const LINKS = {
  proposals: "https://github.com/MacRimi/ProxMenux/discussions/440",
  readme: "https://github.com/MacRimi/ProxMenux/blob/develop/oci/README.md#writing-and-testing-an-oci-compose",
  roadmap: "https://github.com/users/MacRimi/projects/1",
  catalog: "https://github.com/MacRimi/ProxMenux/tree/develop/oci/catalog",
  validation: "https://github.com/MacRimi/ProxMenux/blob/develop/oci/VALIDATION.md",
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
  return <DocPage locale={locale} namespace={NAMESPACE} minutes={12} links={LINKS} />
}
