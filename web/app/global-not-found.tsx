import "./globals.css"
import { Inter } from "next/font/google"
import type { Metadata } from "next"
import { routing } from "@/i18n/routing"

const inter = Inter({ subsets: ["latin"] })

export const metadata: Metadata = {
  title: "Page not found | ProxMenux",
}

// Every page lives under /<locale>/. A path that does not start with a locale
// (/docs/oci-manager, a link written before the locales existed) is sent to the
// same path under the visitor's language, or the default one. A path that
// already starts with a locale is a real miss and keeps the 404.
const LOCALE_REDIRECT = `(function () {
  var locales = ${JSON.stringify(routing.locales)};
  var path = location.pathname;
  var first = path.split("/")[1];
  if (!first || locales.indexOf(first) !== -1) return;
  var locale = ${JSON.stringify(routing.defaultLocale)};
  var preferred = navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language];
  for (var i = 0; i < preferred.length; i++) {
    var code = String(preferred[i] || "").split("-")[0].toLowerCase();
    if (locales.indexOf(code) !== -1) { locale = code; break; }
  }
  if (path.charAt(path.length - 1) !== "/" && !/\\.[^/]*$/.test(path)) path += "/";
  location.replace("/" + locale + path + location.search + location.hash);
})();`

// Rendered for URLs that match no route. The root layout lives under
// app/[locale], so there is no single layout to inherit and this file owns the
// whole document. The export serves it as 404.html for every broken URL,
// whatever its locale, hence the English copy.
export default function GlobalNotFound() {
  return (
    <html lang="en" className="dark">
      <body className={`${inter.className} bg-background text-foreground antialiased`}>
        <script dangerouslySetInnerHTML={{ __html: LOCALE_REDIRECT }} />
        <main className="flex min-h-screen flex-col items-center justify-center gap-4 px-4 text-center">
          <p className="text-6xl font-extrabold">404</p>
          <h1 className="text-xl font-semibold">This page could not be found.</h1>
          <noscript>
            <p>
              Documentation pages start with a language, for example{" "}
              <a href={`/${routing.defaultLocale}/docs/introduction/`} className="text-blue-400 underline hover:text-blue-300">
                /{routing.defaultLocale}/docs/introduction/
              </a>
              .
            </p>
          </noscript>
          <a href={`/${routing.defaultLocale}/`} className="text-blue-400 underline hover:text-blue-300">
            Go to the ProxMenux home page
          </a>
        </main>
      </body>
    </html>
  )
}
