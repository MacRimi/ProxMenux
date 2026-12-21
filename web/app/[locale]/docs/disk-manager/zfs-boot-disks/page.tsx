import type { Metadata } from "next"
import { getTranslations, getMessages } from "next-intl/server"
import { Link } from "@/i18n/navigation"
import { ExternalLink } from "lucide-react"
import { DocHeader } from "@/components/ui/doc-header"
import { Callout } from "@/components/ui/callout"
import { Screenshot } from "@/components/docs/Screenshot"

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>
}): Promise<Metadata> {
  const { locale } = await params
  const t = await getTranslations({ locale, namespace: "docs.diskManager.zfsBootDisks.meta" })
  return {
    title: t("title"),
    description: t("description"),
    openGraph: {
      title: t("ogTitle"),
      description: t("ogDescription"),
      type: "article",
      url: `https://macrimi.github.io/ProxMenux/${locale}/docs/disk-manager/zfs-boot-disks`,
    },
  }
}

type OperationRow = { operation: string; when: string; what: string }
type RelatedItem = { href: string; label: string; tail?: string }

export default async function ZfsBootDisksPage({
  params,
}: {
  params: Promise<{ locale: string }>
}) {
  const { locale } = await params
  const t = await getTranslations({ locale, namespace: "docs.diskManager.zfsBootDisks" })

  const messages = (await getMessages({ locale })) as unknown as {
    docs: { diskManager: { zfsBootDisks: {
      operations: { rows: OperationRow[] }
      review: { steps: string[] }
      related: { items: RelatedItem[] }
    } } }
  }
  const page = messages.docs.diskManager.zfsBootDisks
  const operationRows = page.operations.rows
  const reviewSteps = page.review.steps
  const relatedItems = page.related.items

  const code = (chunks: React.ReactNode) => <code>{chunks}</code>
  const strong = (chunks: React.ReactNode) => <strong>{chunks}</strong>
  const wipeLink = (chunks: React.ReactNode) => (
    <Link href="/docs/disk-manager/format-disk" className="text-blue-600 hover:underline">
      {chunks}
    </Link>
  )
  const kneutronLink = (chunks: React.ReactNode) => (
    <a
      href="https://github.com/kneutron/ansitest"
      target="_blank"
      rel="noopener noreferrer"
      className="text-blue-600 hover:underline inline-flex items-center gap-1"
    >
      {chunks}
      <ExternalLink className="h-3 w-3" aria-hidden />
    </a>
  )

  return (
    <div>
      <DocHeader
        title={t("header.title")}
        description={t("header.description")}
        section={t("header.section")}
        estimatedMinutes={6}
        scriptPath="storage/zfs_boot_disk.sh"
      />

      <Callout variant="info" title={t("intro.title")}>
        {t.rich("intro.body", { code })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("opening.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("opening.body", { strong })}</p>
      <figure className="my-6">
        <Screenshot src="/disk/zfs-boot/operations-menu.png" alt={t("opening.imageAlt")} />
        <figcaption className="text-sm text-gray-500 mt-2 text-center italic">
          {t("opening.imageCaption")}
        </figcaption>
      </figure>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("opening.notNeeded", { code })}</p>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("operations.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t("operations.intro")}</p>
      <div className="overflow-x-auto mb-6">
        <table className="w-full text-sm border border-gray-200 rounded-md">
          <thead className="bg-gray-50">
            <tr>
              <th className="text-left px-3 py-2 font-semibold text-gray-900">{t("operations.colOperation")}</th>
              <th className="text-left px-3 py-2 font-semibold text-gray-900">{t("operations.colWhen")}</th>
              <th className="text-left px-3 py-2 font-semibold text-gray-900">{t("operations.colWhat")}</th>
            </tr>
          </thead>
          <tbody>
            {operationRows.map((row, idx) => (
              <tr key={idx} className="border-t border-gray-200">
                <td className="px-3 py-2 align-top font-medium text-gray-900">{row.operation}</td>
                <td className="px-3 py-2 align-top text-gray-800">{row.when}</td>
                <td className="px-3 py-2 align-top text-gray-800">{row.what}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("newDisk.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("newDisk.body", { wipeLink })}</p>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("review.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t("review.body")}</p>
      <ol className="list-decimal pl-6 mb-4 text-gray-800 leading-relaxed space-y-1">
        {reviewSteps.map((_, idx) => (
          <li key={idx}>{t.rich(`review.steps.${idx}`, { code })}</li>
        ))}
      </ol>
      <p className="mb-4 text-gray-800 leading-relaxed">{t("review.confirm")}</p>
      <p className="mb-4 text-gray-800 leading-relaxed">{t("review.oldDisk")}</p>

      <Callout variant="warning" title={t("failure.title")}>
        {t.rich("failure.body", { code })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("monitor.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("monitor.body", { strong })}</p>

      <p className="mt-8 mb-6 text-sm text-gray-600">{t.rich("credit", { a: kneutronLink })}</p>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("related.heading")}</h2>
      <ul className="list-disc pl-6 mb-6 text-gray-800 leading-relaxed space-y-1">
        {relatedItems.map((item) => (
          <li key={item.href}>
            <Link href={item.href} className="text-blue-600 hover:underline">
              {item.label}
            </Link>
            {item.tail}
          </li>
        ))}
      </ul>
    </div>
  )
}
