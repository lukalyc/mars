import { useEffect, useState } from "react";
import { ArrowLeft, CheckCircle2, Download } from "lucide-react";
import type { MatchManifest } from "../types";
import { formatBytes, formatTime } from "../utils";

export function DriverStationView() {
  const [bundles, setBundles] = useState<MatchManifest[]>([]);
  const [loading, setLoading] = useState(true);

  const load = async () => {
    try {
      const resp = await fetch("/api/bundles?role=ds");
      if (resp.ok) setBundles(await resp.json());
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    load();
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <div className="min-h-screen overflow-y-auto bg-canvas p-6 text-left text-ink-primary">
      <div className="mx-auto max-w-4xl space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-border-subtle bg-surface p-4">
          <div>
            <h1 className="text-2xl font-black text-ink-primary">
              Driver Station Downloads
            </h1>
            <p className="mt-1 text-sm text-ink-muted">
              Download cached match logs and video directly from the Cart Hub over Ethernet.
            </p>
          </div>
          <a
            href="/"
            className="flex h-12 items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-4 font-bold text-ink-primary hover:bg-surface-hover"
          >
            <ArrowLeft className="h-5 w-5" />
            Back to kiosk
          </a>
        </div>

        {loading && bundles.length === 0 ? (
          <div className="rounded-lg border border-border-subtle bg-surface p-6 text-left text-sm text-ink-muted">
            Loading cached matches...
          </div>
        ) : bundles.length === 0 ? (
          <div className="rounded-lg border border-border-subtle bg-surface p-6 text-left text-sm text-ink-muted">
            No cached matches on this Cart Hub yet.
          </div>
        ) : (
          <div className="space-y-4">
            {bundles.map((b) => {
              const logs = b.files.filter((f) => f.category === "robot_log");
              const videos = b.files.filter(
                (f) => f.category === "field_video" || f.category === "limelight_video"
              );
              return (
                <div
                  key={b.bundle_id}
                  className="overflow-hidden rounded-lg border border-border-subtle bg-surface"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-inset px-4 py-3">
                    <div className="flex items-center gap-3">
                      <span className="rounded-sm border border-active-border bg-active-surface px-3 py-1 text-base font-black text-active-text">
                        {b.display_name}
                      </span>
                      <span className="font-semibold text-ink-secondary">{b.event_code}</span>
                      <span className="text-sm text-ink-muted">{formatTime(b.updated_at)}</span>
                    </div>
                    <span className="flex items-center gap-2 text-xs font-bold text-ok-text">
                      <CheckCircle2 className="h-4 w-4" />
                      On cart
                    </span>
                  </div>

                  <div className="divide-y divide-border-subtle">
                    {logs.map((f) => (
                      <div
                        key={f.relative_path}
                        className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-mono text-sm font-semibold text-ink-primary">
                            {f.original_filename}
                          </div>
                          <div className="text-xs text-ink-muted">
                            WPILib log, {formatBytes(f.size_bytes)}
                          </div>
                        </div>
                        <a
                          href={`/api/bundles/${encodeURIComponent(b.bundle_id)}/files/${f.relative_path}?role=ds`}
                          download={f.original_filename}
                          className="flex h-10 items-center gap-2 rounded-md bg-active px-4 text-sm font-black text-ink-inverse hover:bg-active-hover"
                        >
                          <Download className="h-4 w-4" />
                          Download log
                        </a>
                      </div>
                    ))}
                    {videos.map((f) => (
                      <div
                        key={f.relative_path}
                        className="flex flex-wrap items-center justify-between gap-3 px-4 py-3"
                      >
                        <div className="min-w-0">
                          <div className="truncate font-mono text-xs text-ink-secondary">
                            {f.original_filename}
                          </div>
                          <div className="text-xs text-ink-muted">
                            {f.category === "field_video" ? "Field video" : "Limelight video"},{" "}
                            {formatBytes(f.size_bytes)}
                          </div>
                        </div>
                        <a
                          href={`/api/bundles/${encodeURIComponent(b.bundle_id)}/files/${f.relative_path}?role=ds`}
                          download={f.original_filename}
                          className="flex h-10 items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-3 text-xs font-bold text-ink-primary hover:bg-surface-hover"
                        >
                          <Download className="h-4 w-4" />
                          Download video
                        </a>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
