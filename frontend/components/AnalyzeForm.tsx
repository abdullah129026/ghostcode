"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { analyzeRepo, GhostCodeError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export default function AnalyzeForm() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    // A disabled submit button does not stop Enter-key resubmission, so
    // guard here too: one in-flight request means one job, not two.
    if (busy) return;
    setError(null);
    setBusy(true);
    try {
      const job = await analyzeRepo(url.trim());
      router.push(`/report/${job.job_id}`);
    } catch (err) {
      setError(
        err instanceof GhostCodeError
          ? err.message
          : "Something went wrong starting the analysis.",
      );
      setBusy(false);
    }
  }

  return (
    <div>
      <form onSubmit={onSubmit} className="flex flex-col gap-3 sm:flex-row">
        <Input
          type="url"
          required
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://github.com/your-org/your-repo"
          aria-label="GitHub repository URL"
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "analyze-error" : undefined}
          className="h-12 px-4 font-mono"
        />
        <Button
          type="submit"
          size="lg"
          loading={busy}
          className="shrink-0"
        >
          {busy ? "Starting..." : "Analyze this repo"}
        </Button>
      </form>
      {error && (
        <p id="analyze-error" role="alert" className="mt-3 text-sm text-clay">
          {error}
        </p>
      )}
      <p className="mt-3 text-sm text-ink-soft">
        Free for public repos. No credit card required.{" "}
        <Link
          href="/report/sample"
          className="underline transition-colors hover:text-ink"
        >
          See a sample report
        </Link>
      </p>
    </div>
  );
}
