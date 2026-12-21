import { useEffect, useRef, useState } from "react";
import { AlertTriangle, ArrowLeft, CheckCircle2, Download, Search, Upload, X } from "lucide-react";
import type { CartLiveStatus, MatchManifest } from "../types";
import { formatBytes, formatMatchDisplayLabel, formatTime, readErrorDetail } from "../utils";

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

function encodeRelativePath(relativePath: string): string {
  return relativePath
    .split("/")
    .map((seg) => encodeURIComponent(seg))
    .join("/");
}

function isLoopbackHost(hostname: string): boolean {
  const lower = hostname.toLowerCase();
  return lower === "localhost" || lower === "127.0.0.1" || lower === "::1" || lower === "[::1]";
}

interface UploadSummary {
  successMessage: string | null;
  errors: string[];
}

export function DriverStationView() {
  const [bundles, setBundles] = useState<MatchManifest[]>([]);
  const [status, setStatus] = useState<CartLiveStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [offlineError, setOfflineError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadSummary, setUploadSummary] = useState<UploadSummary | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  const lastRawRef = useRef<string>("");
  const showKioskLink =
    typeof window !== "undefined" && isLoopbackHost(window.location.hostname);

  const load = async () => {
    try {
      const [bundlesResp, statusResp] = await Promise.all([
        fetch("/api/bundles?role=ds"),
        fetch("/api/status"),
      ]);
      if (!bundlesResp.ok) {
        const detail = await readErrorDetail(bundlesResp);
        setOfflineError(detail ?? `Cart Hub returned HTTP ${bundlesResp.status}.`);
        return;
      }
      const text = await bundlesResp.text();
      if (text !== lastRawRef.current) {
        const parsed = JSON.parse(text);
        lastRawRef.current = text;
        setBundles(parsed);
      }
      if (statusResp.ok) {
        setStatus(await statusResp.json());
      }
      setOfflineError(null);
    } catch {
      setOfflineError("Cart Hub unreachable — check Ethernet connection and retrying automatically.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    const onVis = () => {
      if (!document.hidden) void load();
    };
    const timer = window.setInterval(() => {
      if (!document.hidden) void load();
    }, 4000);
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, []);

  const handleUploadDsLogs = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setUploading(true);
    setUploadSummary(null);
    let activeCount = 0;
    let stagedCount = 0;
    const activeTargets = new Set<string>();
    let stagedReason: string | null = null;
    const errors: string[] = [];

    try {
      for (const file of Array.from(files)) {
        try {
          const form = new FormData();
          form.append("file", file, file.name);
          const resp = await fetch("/api/ds/upload", { method: "POST", body: form });
          if (!resp.ok) {
            const detail = await readErrorDetail(resp);
            errors.push(`${file.name}: ${detail ?? `HTTP ${resp.status}`}`);
            continue;
          }
          const data: {
            bundle_id?: string;
            display_name?: string;
            file?: { sort_reason?: string | null };
          } = await resp.json().catch(() => ({}));
          if (data.bundle_id === "_STAGING_INBOX") {
            stagedCount += 1;
            if (!stagedReason && data.file?.sort_reason) {
              stagedReason = data.file.sort_reason;
            }
          } else {
            activeCount += 1;
            if (data.display_name) {
              activeTargets.add(data.display_name);
            } else if (data.bundle_id) {
              activeTargets.add(data.bundle_id);
            }
          }
        } catch {
          errors.push(`${file.name}: could not reach Cart Hub`);
        }
      }

      const parts: string[] = [];
      if (activeCount > 0) {
        const targetText =
          activeTargets.size === 1
            ? formatMatchDisplayLabel(Array.from(activeTargets)[0])
            : status?.session.mode === "active" && status.session.display_name
              ? `active match (${formatMatchDisplayLabel(status.session.display_name)})`
              : "active match";
        parts.push(
          `Uploaded ${activeCount} Driver Station file${activeCount === 1 ? "" : "s"} to ${targetText}.`
        );
      }
      if (stagedCount > 0) {
        const reasonSuffix = stagedReason ? ` (${stagedReason})` : "";
        parts.push(
          `Uploaded ${stagedCount} Driver Station file${stagedCount === 1 ? "" : "s"} to Staging Inbox${reasonSuffix} — assign on Cart kiosk.`
        );
      }

      setUploadSummary({
        successMessage: parts.length > 0 ? parts.join(" ") : null,
        errors,
      });
      await load();
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const activeMatchDisplay =
    status?.session.mode === "active" && status.session.display_name
      ? formatMatchDisplayLabel(status.session.display_name)
      : null;
  const activeEventDisplay = status?.event_code || null;

  const trimmedQuery = searchQuery.trim().toLowerCase();
  const filteredBundles = trimmedQuery
    ? bundles.filter((b) => {
        if (b.display_name.toLowerCase().includes(trimmedQuery)) return true;
        if (
          formatMatchDisplayLabel(b.display_name, b.season_year, b.match_type, b.match_number)
            .toLowerCase()
            .includes(trimmedQuery)
        ) {
          return true;
        }
        if (b.event_code.toLowerCase().includes(trimmedQuery)) return true;
        if (b.bundle_id.toLowerCase().includes(trimmedQuery)) return true;
        if (b.custom_label && b.custom_label.toLowerCase().includes(trimmedQuery)) return true;
        return b.files.some((f) => f.original_filename.toLowerCase().includes(trimmedQuery));
      })
    : bundles;

  return (
    <div className="stars h-screen select-text overflow-y-auto p-6 text-left text-ink-primary">
      <div className="mx-auto max-w-4xl space-y-6">
        {offlineError && (
          <div
            role="alert"
            data-testid="ds-offline-banner"
            className="flex items-center gap-3 rounded-hig-card border border-hig-err-border bg-hig-err-surface px-4 py-3 text-sm font-semibold text-hig-err-text"
          >
            <AlertTriangle className="h-5 w-5 shrink-0" />
            <span>{offlineError}</span>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-4 rounded-hig-card border border-hig-sep-hairline hig-glass p-4">
          <div className="min-w-0 flex-1">
            <h1 className="text-2xl font-bold text-ink-primary">
              Driver Station Hub
            </h1>
            <p className="mt-1 text-sm text-ink-muted">
              Download cached match logs (.wpilog, .hoot) and video, or push .dslog / .dsevents files to the Cart Hub.
            </p>
            <div className="mt-2.5 flex flex-wrap items-center gap-2 text-xs">
              <span className="rounded-full border border-hig-sep-subtle bg-hig-inset px-3 py-1 font-mono font-semibold text-hig-ink-secondary">
                Event: {activeEventDisplay ?? "—"}
              </span>
              <span
                className={`rounded-full border px-3 py-1 font-mono font-semibold ${
                  activeMatchDisplay
                    ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                    : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                }`}
              >
                Active Match: {activeMatchDisplay ?? "Unset (uploads go to Staging Inbox)"}
              </span>
            </div>
            {uploadSummary?.successMessage && (
              <p className="mt-2 text-xs font-bold text-hig-ok-text">
                {uploadSummary.successMessage}
              </p>
            )}
            {uploadSummary && uploadSummary.errors.length > 0 && (
              <div
                role="alert"
                className="mt-2 rounded-hig-sm border border-hig-err-border bg-hig-err-surface px-3 py-2 text-xs text-hig-err-text"
              >
                <div className="font-bold">
                  {uploadSummary.errors.length} upload error
                  {uploadSummary.errors.length === 1 ? "" : "s"}:
                </div>
                <ul className="mt-1 list-disc space-y-0.5 pl-4">
                  {uploadSummary.errors.map((err, idx) => (
                    <li key={`${idx}-${err}`}>{err}</li>
                  ))}
                </ul>
              </div>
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
              className="flex h-12 items-center gap-2 rounded-hig-control hig-btn-primary px-4 text-sm"
            >
              <Upload className="h-4 w-4" />
              {uploading ? "Uploading..." : "Upload DS logs"}
            </button>
            {showKioskLink && (
              <a
                href="/"
                className="flex h-12 items-center gap-2 rounded-hig-control hig-btn-tertiary hig-hover-surface px-4"
              >
                <ArrowLeft className="h-5 w-5" />
                Back to kiosk
              </a>
            )}
          </div>
        </div>

        {/* Search / Filter Input */}
        <div className="flex items-center gap-2 rounded-hig-card border border-hig-sep-hairline hig-glass px-4 py-2.5">
          <Search className="h-4 w-4 shrink-0 text-hig-ink-tertiary" />
          <input
            type="search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Filter by match, event, or filename (e.g. Q42, Manor, .wpilog)…"
            aria-label="Filter matches and events"
            className="h-9 min-w-0 flex-1 bg-transparent text-sm text-hig-ink-primary placeholder:text-hig-ink-tertiary outline-none"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery("")}
              aria-label="Clear filter"
              className="flex h-8 w-8 items-center justify-center rounded-hig-sm text-hig-ink-secondary hig-hover-surface"
            >
              <X className="h-4 w-4" />
            </button>
          )}
        </div>

        {loading && bundles.length === 0 ? (
          <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-6 text-left text-sm text-ink-muted">
            Loading cached matches...
          </div>
        ) : bundles.length === 0 ? (
          <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-6 text-left text-sm text-ink-muted">
            No cached matches on this Cart Hub yet.
          </div>
        ) : filteredBundles.length === 0 ? (
          <div className="rounded-hig-card border border-hig-sep-hairline hig-glass p-6 text-left text-sm text-ink-muted">
            No matches match &ldquo;{searchQuery}&rdquo;.
          </div>
        ) : (
          <div className="space-y-4">
            {filteredBundles.map((b) => {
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
                  className="overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border-subtle bg-inset px-4 py-3">
                    <div className="flex items-center gap-3">
                      <span className="rounded-full bg-hig-control px-3 py-1 font-mono text-base font-bold text-hig-ink-primary">
                        {formatMatchDisplayLabel(b.display_name, b.season_year, b.match_type, b.match_number)}
                      </span>
                      <span className="font-semibold text-ink-secondary">{b.event_code}</span>
                      <span className="text-sm text-ink-muted">{formatTime(b.updated_at)}</span>
                    </div>
                    <span className="flex items-center gap-2 text-xs font-bold text-hig-ok-text">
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
                          href={`/api/bundles/${encodeURIComponent(b.bundle_id)}/files/${encodeRelativePath(f.relative_path)}?role=ds`}
                          download={f.original_filename}
                          className="flex h-10 items-center gap-2 rounded-hig-control hig-btn-secondary px-4 text-sm"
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
                          href={`/api/bundles/${encodeURIComponent(b.bundle_id)}/files/${encodeRelativePath(f.relative_path)}?role=ds`}
                          download={f.original_filename}
                          className="flex h-10 items-center gap-2 rounded-hig-control hig-btn-tertiary hig-hover-surface px-3 text-xs"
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
