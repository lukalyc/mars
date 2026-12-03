import { useEffect, useRef, useState } from "react";
import { ArrowLeft, CheckCircle2, Download, Upload } from "lucide-react";
import type { MatchManifest } from "../types";
import { formatBytes, formatTime } from "../utils";

function formatLogLabel(category: string): string {
  switch (category) {
    case "hoot_log":
      return "CTRE .hoot log";
    case "ds_log":
      return "Driver Station log";
    default:
      return "WPILib log";
  }
}

export function DriverStationView() {
  const [bundles, setBundles] = useState<MatchManifest[]>([]);
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [uploadStatus, setUploadStatus] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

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

  const handleUploadDsLogs = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setUploading(true);
    setUploadStatus(null);
    let uploaded = 0;
    try {
      for (const file of Array.from(files)) {
        const form = new FormData();
        form.append("file", file, file.name);
        const resp = await fetch("/api/ds/upload", { method: "POST", body: form });
        if (resp.ok) uploaded += 1;
      }
      setUploadStatus(`Uploaded ${uploaded} Driver Station file${uploaded === 1 ? "" : "s"} to active match.`);
      await load();
    } catch {
      setUploadStatus("Failed to upload Driver Station logs.");
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  return (
    <div className="min-h-screen overflow-y-auto bg-canvas p-6 text-left text-ink-primary">
      <div className="mx-auto max-w-4xl space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4 rounded-lg border border-border-subtle bg-surface p-4">
          <div>
            <h1 className="text-2xl font-black text-ink-primary">
              Driver Station Hub
            </h1>
            <p className="mt-1 text-sm text-ink-muted">
              Download cached match logs (.wpilog, .hoot) and video, or push .dslog / .dsevents files to the Cart Hub.
            </p>
            {uploadStatus && (
              <p className="mt-2 text-xs font-bold text-ok-text">{uploadStatus}</p>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".dslog,.dsevents"
              onChange={(e) => handleUploadDsLogs(e.target.files)}
              className="hidden"
            />
            <button
              type="button"
              disabled={uploading}
              onClick={() => fileInputRef.current?.click()}
              className="flex h-12 items-center gap-2 rounded-md bg-active px-4 text-sm font-black text-ink-inverse hover:bg-active-hover disabled:opacity-50"
            >
              <Upload className="h-4 w-4" />
              {uploading ? "Uploading..." : "Upload DS logs"}
            </button>
            <a
              href="/"
              className="flex h-12 items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-4 font-bold text-ink-primary hover:bg-surface-hover"
            >
              <ArrowLeft className="h-5 w-5" />
              Back to kiosk
            </a>
          </div>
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
              const logs = b.files.filter(
                (f) =>
                  f.category === "robot_log" ||
                  f.category === "hoot_log" ||
                  f.category === "ds_log"
              );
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
                            {formatLogLabel(f.category)}, {formatBytes(f.size_bytes)}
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
