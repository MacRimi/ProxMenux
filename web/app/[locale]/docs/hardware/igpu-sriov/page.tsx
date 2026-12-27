import fs from "fs"
import path from "path"
import type { Metadata } from "next"
import { getTranslations, getMessages } from "next-intl/server"
import { Link } from "@/i18n/navigation"
import { DocHeader } from "@/components/ui/doc-header"
import { Callout } from "@/components/ui/callout"
import { Prerequisites } from "@/components/ui/prerequisites"
import { Steps } from "@/components/ui/steps"
import CopyableCode from "@/components/CopyableCode"

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>
}): Promise<Metadata> {
  const { locale } = await params
  const t = await getTranslations({ locale, namespace: "docs.hardware.igpuSriov.meta" })
  return {
    title: t("title"),
    description: t("description"),
  }
}

type CompareRow = { feature: string; vf: string; whole: string; lxc: string }
type FileItem = { path: string; desc: string }
type StatusRow = { state: string; meaning: string }
type RelatedItem = { label: string; href: string; tail?: string }
type Platform = { name: string; device_ids: string[]; verified?: boolean }

// The menu and the Monitor read the same list.
function readPlatforms(): Platform[] {
  try {
    const file = path.join(process.cwd(), "..", "scripts", "gpu_tpu", "intel_sriov_platforms.json")
    const data = JSON.parse(fs.readFileSync(file, "utf8")) as { platforms?: Platform[] }
    return Array.isArray(data.platforms) ? data.platforms : []
  } catch {
    return []
  }
}

export default async function IgpuSriovPage({
  params,
}: {
  params: Promise<{ locale: string }>
}) {
  const { locale } = await params
  const t = await getTranslations({ locale, namespace: "docs.hardware.igpuSriov" })

  const messages = (await getMessages({ locale })) as unknown as {
    docs: { hardware: { igpuSriov: {
      compare: { rows: CompareRow[] }
      howItWorks: { fileItems: FileItem[] }
      menu: { actions: string[] }
      status: { rows: StatusRow[] }
      related: { items: RelatedItem[] }
    } } }
  }
  const page = messages.docs.hardware.igpuSriov
  const platforms = readPlatforms()

  const code = (chunks: React.ReactNode) => <code>{chunks}</code>
  const strong = (chunks: React.ReactNode) => <strong>{chunks}</strong>
  const kbd = (chunks: React.ReactNode) => (
    <kbd className="rounded border border-gray-300 bg-gray-100 px-1.5 py-0.5 text-xs font-mono">{chunks}</kbd>
  )
  const lxcLink = (chunks: React.ReactNode) => (
    <Link href="/docs/hardware/igpu-acceleration-lxc" className="text-blue-700 hover:underline">{chunks}</Link>
  )
  const vmLink = (chunks: React.ReactNode) => (
    <Link href="/docs/hardware/gpu-vm-passthrough" className="text-blue-700 hover:underline">{chunks}</Link>
  )
  const switchLink = (chunks: React.ReactNode) => (
    <Link href="/docs/hardware/switch-gpu-mode" className="text-blue-700 hover:underline">{chunks}</Link>
  )
  const monitorLink = (chunks: React.ReactNode) => (
    <Link href="/docs/monitor/dashboard/hardware" className="text-blue-700 hover:underline">{chunks}</Link>
  )

  const th = "border border-gray-200 px-3 py-2 text-left text-gray-900"
  const td = "border border-gray-200 px-3 py-2"

  return (
    <div>
      <DocHeader
        title={t("header.title")}
        description={t("header.description")}
        section={t("header.section")}
        estimatedMinutes={15}
        scriptPath="gpu_tpu/intel_igpu_sriov.sh"
      />

      <Callout variant="info" title={t("intro.title")}>
        {t.rich("intro.body", { code, strong })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("compare.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t("compare.intro")}</p>
      <div className="my-4 overflow-x-auto">
        <table className="min-w-full border border-gray-200 text-sm">
          <thead className="bg-gray-100">
            <tr>
              <th className={th}>{t("compare.headerFeature")}</th>
              <th className={th}>{t("compare.headerVf")}</th>
              <th className={th}>
                <Link href="/docs/hardware/gpu-vm-passthrough" className="text-blue-700 hover:underline">
                  {t("compare.headerWhole")}
                </Link>
              </th>
              <th className={th}>
                <Link href="/docs/hardware/igpu-acceleration-lxc" className="text-blue-700 hover:underline">
                  {t("compare.headerLxc")}
                </Link>
              </th>
            </tr>
          </thead>
          <tbody className="text-gray-800">
            {page.compare.rows.map((row, idx) => (
              <tr key={idx}>
                <td className={td}>{row.feature}</td>
                <td className={td}>{row.vf}</td>
                <td className={td}>{row.whole}</td>
                <td className={td}>{row.lxc}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Prerequisites
        title={t("prereqs.title")}
        items={[
          { label: <>{t.rich("prereqs.host", { strong })}</> },
          { label: <>{t.rich("prereqs.kernel", { strong, code })}</>, check: t("prereqs.kernelCheck") },
          { label: <>{t.rich("prereqs.platform", { strong, code })}</>, check: t("prereqs.platformCheck") },
          { label: <>{t.rich("prereqs.iommu", { strong })}</>, check: t("prereqs.iommuCheck") },
        ]}
      />

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("platforms.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("platforms.intro", { code })}</p>
      {platforms.length > 0 && (
        <div className="my-4 overflow-x-auto">
          <table className="min-w-full border border-gray-200 text-sm">
            <thead className="bg-gray-100">
              <tr>
                <th className={th}>{t("platforms.headerPlatform")}</th>
                <th className={th}>{t("platforms.headerIds")}</th>
                <th className={th}>{t("platforms.headerStatus")}</th>
              </tr>
            </thead>
            <tbody className="text-gray-800">
              {platforms.map((platform) => (
                <tr key={platform.name}>
                  <td className={`${td} whitespace-nowrap`}>{platform.name}</td>
                  <td className={td}>
                    <code className="text-xs">{platform.device_ids.join(", ")}</code>
                  </td>
                  <td className={td}>
                    {platform.verified ? t("platforms.verifiedLabel") : t("platforms.listedLabel")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Callout variant="tip" title={t("platforms.verifiedTitle")}>
        {t.rich("platforms.verifiedBody", { code })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("howItWorks.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("howItWorks.driver", { code })}</p>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("howItWorks.service", { code })}</p>
      <p className="mb-2 text-gray-800 leading-relaxed">{t("howItWorks.files")}</p>
      <ul className="list-disc pl-6 space-y-1 text-gray-800 mb-4">
        {page.howItWorks.fileItems.map((item) => (
          <li key={item.path}>
            <code>{item.path}</code> — {item.desc}
          </li>
        ))}
      </ul>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("menu.heading")}</h2>
      <p className="mb-3 text-gray-800 leading-relaxed">{t.rich("menu.body", { strong })}</p>
      <ul className="list-disc pl-6 space-y-1 text-gray-800 mb-4">
        {page.menu.actions.map((_, idx) => (
          <li key={idx}>{t.rich(`menu.actions.${idx}`, { strong })}</li>
        ))}
      </ul>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("enable.heading")}</h2>
      <Steps>
        <Steps.Step title={t("enable.checks.title")}>
          <p className="mb-3 text-gray-800">{t.rich("enable.checks.body", { code })}</p>
        </Steps.Step>
        <Steps.Step title={t("enable.count.title")}>
          <p className="mb-3 text-gray-800">{t("enable.count.body")}</p>
        </Steps.Step>
        <Steps.Step title={t("enable.apply.title")}>
          <p className="mb-3 text-gray-800">{t("enable.apply.body")}</p>
        </Steps.Step>
        <Steps.Step title={t("enable.reboot.title")}>
          <p className="mb-3 text-gray-800">{t("enable.reboot.body")}</p>
        </Steps.Step>
      </Steps>

      <h3 className="text-lg font-semibold mt-6 mb-2 text-gray-900">{t("status.heading")}</h3>
      <p className="mb-3 text-gray-800 leading-relaxed">{t("status.intro")}</p>
      <div className="my-4 overflow-x-auto">
        <table className="min-w-full border border-gray-200 text-sm">
          <thead className="bg-gray-100">
            <tr>
              <th className={th}>{t("status.headerState")}</th>
              <th className={th}>{t("status.headerMeaning")}</th>
            </tr>
          </thead>
          <tbody className="text-gray-800">
            {page.status.rows.map((row) => (
              <tr key={row.state}>
                <td className={`${td} whitespace-nowrap`}>{row.state}</td>
                <td className={td}>{row.meaning}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("monitor.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("monitor.body", { monitorLink })}</p>
      <Callout variant="warning" title={t("monitor.adminTitle")}>
        {t("monitor.adminBody")}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("assign.heading")}</h2>
      <p className="mb-3 text-gray-800 leading-relaxed">{t.rich("assign.body1", { strong })}</p>
      <p className="mb-3 text-gray-800 leading-relaxed">{t("assign.body2")}</p>
      <CopyableCode
        code={`# /etc/pve/qemu-server/<vmid>.conf
machine: q35
hostpci0: 0000:00:02.1,pcie=1`}
        className="my-4"
      />
      <Callout variant="danger" title={t("assign.pfTitle")}>
        {t.rich("assign.pfBody", { code })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("linux.heading")}</h2>
      <p className="mb-3 text-gray-800 leading-relaxed">{t.rich("linux.body1", { code })}</p>
      <p className="mb-3 text-gray-800 leading-relaxed">{t.rich("linux.body2", { code })}</p>
      <CopyableCode
        code={`cat <<'EOF' | sudo tee /etc/modprobe.d/xe-sriov.conf
options xe force_probe=46a3
options i915 force_probe=!46a3
EOF
sudo update-initramfs -u
sudo reboot`}
        className="my-4"
      />
      <p className="mb-3 text-gray-800 leading-relaxed">{t.rich("linux.body3", { code })}</p>
      <CopyableCode
        code={`sudo dmesg | grep -i 'sr-iov'
ls -l /dev/dri
vainfo`}
        className="my-4"
      />

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("windows.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t("windows.body")}</p>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("lxc.heading")}</h2>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("lxc.body", { code, lxcLink })}</p>
      <Callout variant="warning" title={t("lxc.renumberTitle")}>
        {t.rich("lxc.renumberBody", { code, strong })}
      </Callout>
      <Callout variant="warning" title={t("lxc.driversTitle")}>
        {t("lxc.driversBody")}
      </Callout>

      <Callout variant="info" title={t("exclusive.title")}>
        {t.rich("exclusive.body", { code, vmLink, switchLink })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("disable.heading")}</h2>
      <p className="mb-3 text-gray-800 leading-relaxed">{t.rich("disable.body1", { strong })}</p>
      <p className="mb-4 text-gray-800 leading-relaxed">{t.rich("disable.body2", { strong })}</p>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("verification.heading")}</h2>
      <p className="mb-3 text-gray-800 leading-relaxed">{t("verification.body")}</p>
      <CopyableCode
        code={`cat /proc/cmdline
lspci -nnk -s 00:02
cat /sys/bus/pci/devices/0000:00:02.0/sriov_numvfs
systemctl status proxmenux-igpu-sriov.service
ls -l /dev/dri/by-path/`}
        className="my-4"
      />

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("troubleshoot.heading")}</h2>

      <Callout variant="troubleshoot" title={t("troubleshoot.noDeviceTitle")}>
        {t.rich("troubleshoot.noDeviceBody", { code })}
      </Callout>

      <Callout variant="troubleshoot" title={t("troubleshoot.pendingTitle")}>
        {t.rich("troubleshoot.pendingBody", { code })}
      </Callout>

      <Callout variant="troubleshoot" title={t("troubleshoot.driverTitle")}>
        {t.rich("troubleshoot.driverBody", { code })}
      </Callout>

      <Callout variant="troubleshoot" title={t("troubleshoot.noVfsTitle")}>
        {t.rich("troubleshoot.noVfsBody", { code })}
      </Callout>

      <Callout variant="troubleshoot" title={t("troubleshoot.guestTitle")}>
        {t("troubleshoot.guestBody")}
      </Callout>

      <Callout variant="troubleshoot" title={t("troubleshoot.lxcTitle")}>
        {t.rich("troubleshoot.lxcBody", { code, strong })}
      </Callout>

      <Callout variant="troubleshoot" title={t("troubleshoot.bootTitle")}>
        {t.rich("troubleshoot.bootBody", { code, kbd, strong })}
      </Callout>

      <h2 className="text-2xl font-semibold mt-10 mb-4 text-gray-900">{t("related.heading")}</h2>
      <ul className="list-disc pl-6 text-gray-800 leading-relaxed space-y-1">
        {page.related.items.map((item) => (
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
