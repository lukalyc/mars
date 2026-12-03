import { useEffect, useState } from "react";
import { Check, RefreshCw, X } from "lucide-react";
import type { RemoteLogFile } from "../types";
import { formatBytes } from "../utils";

interface Props {
  onClose: () => void;
  onDownloadComplete: () => void;
}

export function BrowseLogsModal({ onClose, onDownloadComplete }: Props) {
  const [logs, setLogs] = useState<RemoteLogFile[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [showStubs, setShowStubs] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [downloading, setDownloading] = useState(false);

  const fetchLogs = async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await fetch("/api/robot/logs");
      if (!resp.ok) throw new Error(await resp.text());
      const data: RemoteLogFile[] = await resp.json();
      setLogs(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to reach roboRIO");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchLogs();
  }, []);

  const visibleLogs = showStubs ? logs : logs.filter((l) => !l.is_stub);

  const toggle = (remotePath: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(remotePath)) next.delete(remotePath);
      else next.add(remotePath);
      return next;
    });
  };

  const handleDownload = async () => {
    if (selected.size === 0) return;
    setDownloading(true);
    try {
      await fetch("/api/robot/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ remote_paths: Array.from(selected) }),
      });
      onDownloadComplete();
      onClose();
    } finally {
      setDownloading(false);
    }
  };

  const totalSelectedBytes = visibleLogs
    .filter((l) => selected.has(l.remote_path))
    .reduce((acc, l) => acc + l.size_bytes, 0);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-scrim p-4">
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col rounded-lg border border-border-strong bg-surface p-4 text-left">
        <div className="mb-3 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-xl font-bold text-ink-primary">roboRIO Logs</h2>
            <p className="text-sm text-ink-muted">
              Select FMS or practice logs to copy to the cart.
            </p>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={fetchLogs}
              aria-label="Refresh roboRIO logs"
              className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
            >
              <RefreshCw className={`h-6 w-6 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close log browser"
              className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
            >
              <X className="h-6 w-6" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto rounded-md border border-border-subtle bg-inset p-2">
          {error ? (
            <div className="p-4 text-left text-sm text-err-text">{error}</div>
          ) : visibleLogs.length === 0 && !loading ? (
            <div className="p-4 text-left text-sm text-ink-muted">
              No log files found on roboRIO.
            </div>
          ) : (
            <div className="space-y-2">
              {visibleLogs.map((log) => {
                const isSel = selected.has(log.remote_path);
                return (
                  <button
                    key={log.remote_path}
                    type="button"
                    onClick={() => toggle(log.remote_path)}
                    className={`flex min-h-16 w-full items-center justify-between rounded-md border px-4 py-3 text-left transition ${
                      isSel
                        ? "border-active-border bg-active-surface"
                        : "border-border-subtle bg-surface active:bg-surface-hover"
                    }`}
                  >
                    <div className="flex items-center gap-3 overflow-hidden">
                      <div
                        className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-sm border ${
                          isSel
                            ? "border-active-border bg-active text-ink-inverse"
                            : "border-border-strong"
                        }`}
                      >
                        {isSel && <Check className="h-5 w-5" />}
                      </div>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span
                            className={`rounded-sm px-2 py-1 text-xs font-bold ${
                              log.log_kind === "hoot"
                                ? "border border-ok-border bg-ok-surface text-ok-text"
                                : log.is_fms
                                  ? "border border-active-border bg-active-surface text-active-text"
                                  : "border border-warn-border bg-warn-surface text-warn-text"
                            }`}
                          >
                            {log.log_kind === "hoot"
                              ? "CTRE HOOT"
                              : log.is_fms
                                ? `${log.event_code} ${log.match_id}`
                                : "NO FMS"}
                          </span>
                          <span className="truncate font-mono text-sm text-ink-primary">
                            {log.filename}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="ml-3 flex shrink-0 items-center gap-3">
                      <span className="text-sm font-semibold text-ink-secondary">
                        {formatBytes(log.size_bytes)}
                      </span>
                      <span
                        className={`rounded-sm px-2 py-1 text-xs font-bold ${
                          log.on_cart
                            ? "border border-ok-border bg-ok-surface text-ok-text"
                            : "border border-border-subtle bg-surface-alt text-ink-secondary"
                        }`}
                      >
                        {log.on_cart ? "On cart" : "New"}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <button
            type="button"
            onClick={() => setShowStubs((v) => !v)}
            className={`h-14 rounded-md border px-4 text-sm font-bold ${
              showStubs
                ? "border-active-border bg-active-surface text-active-text"
                : "border-border-strong bg-surface-alt text-ink-secondary active:bg-surface-hover"
            }`}
          >
            {showStubs ? "Hide boot stubs (< 50 KB)" : "Show boot stubs (< 50 KB)"}
          </button>

          <button
            type="button"
            disabled={selected.size === 0 || downloading}
            onClick={handleDownload}
            className="h-14 rounded-md bg-ok px-6 text-base font-black text-ink-inverse disabled:opacity-40 active:bg-ok-hover"
          >
            {downloading
              ? "Copying..."
              : `Copy selected (${selected.size}, ${formatBytes(totalSelectedBytes)})`}
          </button>
        </div>
      </div>
    </div>
  );
}
