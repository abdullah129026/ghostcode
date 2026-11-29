import Link from "next/link";
import { buttonVariants } from "@/components/ui/button";

// Sticky glass header: a real blur with a subtle border, so the nav stays
// readable over any content scrolling beneath it in light and dark. The
// glass is the header only, never static content blocks.
export default function SiteHeader() {
  return (
    <header className="sticky top-0 z-50 border-b border-line bg-paper/80 backdrop-blur-md">
      <div className="mx-auto flex max-w-5xl items-center justify-between px-6 py-4">
        <Link href="/" className="text-lg font-semibold tracking-tight">
          GhostCode
        </Link>
        <nav className="flex items-center gap-6 text-sm text-ink-soft">
          <Link
            href="/#how-it-works"
            className="transition-colors hover:text-ink"
          >
            How it works
          </Link>
          <Link
            href="/report/sample"
            className="transition-colors hover:text-ink"
          >
            Sample report
          </Link>
          <a
            href="https://github.com/abdullah129026/ghostcode"
            target="_blank"
            rel="noreferrer"
            className="transition-colors hover:text-ink"
          >
            GitHub
          </a>
          <Link
            href="/#analyze"
            className={buttonVariants({ variant: "primary", size: "sm" })}
          >
            Analyze a repo
          </Link>
        </nav>
      </div>
    </header>
  );
}
