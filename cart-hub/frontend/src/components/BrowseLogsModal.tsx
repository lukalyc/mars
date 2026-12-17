import { useEffect, useState } from "react";
import { AlertTriangle, Check, RefreshCw, X } from "lucide-react";
import { apiJson, apiPost } from "../api";
import type { RemoteLogFile } from "../types";
import { formatBytes } from "../utils";
import { PressableButton } from "./PressableButton";

interface Props {
  isDemo?: boolean;
  onClose: () => void;
  onDownloadComplete: (error?: string) => void;
}

export function BrowseLogsModal({ isDemo = false, onClose, onDownloadComplete }: Props) {
  const [logs, setLogs] = useState<RemoteLogFile[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [showStubs, setShowStubs] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchLogs = async () => {
    if (isDemo) {
      setLogs([]);
      setSelected(new Set());
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await apiJson<RemoteLogFile[]>(
        "/api/robot/logs",
        undefined,
        "Could not reach the roboRIO."
      );
      setLogs(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not reach the roboRIO.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void fetchLogs();
  }, [isDemo]);

  const visibleLogs = showStubs ? logs : logs.filter((l) => !l.is_stub);

  useEffect(() => {
    const visiblePaths = new Set(visibleLogs.map((l) => l.remote_path));
    setSelected((prev) => {
      let changed = false;
      const next = new Set<string>();
      for (const p of prev) {
        if (visiblePaths.has(p)) next.add(p);
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [showStubs, logs]);

  const visibleSelectedLogs = visibleLogs.filter((l) => selected.has(l.remote_path));

  const toggle = (remotePath: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(remotePath)) next.delete(remotePath);
      else next.add(remotePath);
      return next;
    });
  };

  const handleDownload = async () => {
    if (visibleSelectedLogs.length === 0) return;
    const paths = visibleSelectedLogs.map((l) => l.remote_path);
    // Close first so the operator can watch copy progress on the Live view.
    onClose();
    if (isDemo) {
      onDownloadComplete();
      return;
    }
    try {
      await apiPost(
        "/api/robot/download",
        { remote_paths: paths },
        "Could not copy logs from the roboRIO."
      );
      onDownloadComplete();
    } catch (err) {
      // The dialog is already gone, so the parent surfaces the failure.
      onDownloadComplete(
        err instanceof Error ? err.message : "Could not reach the cart backend."
      );
    }
  };

  const totalSelectedBytes = visibleSelectedLogs.reduce((acc, l) => acc + l.size_bytes, 0);

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[88vh] w-full max-w-3xl flex-col rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              roboRIO logs
            </h2>
            <p className="text-[14px] text-hig-ink-secondary">
              Select FMS or practice logs to copy to cart storage.
            </p>
          </div>
          <div className="flex gap-2.5">
            <PressableButton
              onClick={fetchLogs}
              aria-label="Refresh roboRIO logs"
              data-tip="Refresh roboRIO logs."
              className="hig-tip flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            >
              <RefreshCw className={`h-5 w-5 ${loading ? "animate-spin" : ""}`} />
            </PressableButton>
            <PressableButton
              onClick={onClose}
              aria-label="Close log browser"
              data-tip="Close log browser."
              className="hig-tip flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            >
              <X className="h-5 w-5" />
            </PressableButton>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-2.5">
          {error ? (
            <div className="flex items-start gap-3 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-4 py-3 text-left">
              <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-hig-err-text" />
              <div className="min-w-0 flex-1">
                <div className="text-[14px] font-semibold text-hig-err-text">{error}</div>
                <div className="text-[13px] text-hig-ink-secondary">
                  Connect the robot over Ethernet and retry.
                </div>
              </div>
              <PressableButton
                onClick={fetchLogs}
                disabled={loading}
                className="flex h-12 min-h-[48px] shrink-0 items-center justify-center rounded-hig-control border border-hig-err-border bg-hig-surface-raised px-4 text-[13px] font-semibold text-hig-err-text hig-hover-surface"
              >
                Retry
              </PressableButton>
            </div>
          ) : visibleLogs.length === 0 && !loading ? (
            <div className="p-4 text-left text-[14px] text-hig-ink-tertiary">
              No log files found on roboRIO.
            </div>
          ) : (
            <div className="space-y-2">
              {visibleLogs.map((log) => {
                const isSel = selected.has(log.remote_path);
                return (
                  <PressableButton
                    key={log.remote_path}
                    pressedScale={0.99}
                    onClick={() => toggle(log.remote_path)}
                    className={`flex min-h-16 w-full items-center justify-between rounded-hig-control border px-4 py-3 text-left ${
                      isSel
                        ? "border-hig-active-border bg-hig-active-surface"
                        : "border-hig-sep-hairline bg-white/[0.04] hig-hover-row"
                    }`}
                  >
                    <div className="flex items-center gap-3.5 overflow-hidden">
                      <div
                        className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-hig-sm border ${
                          isSel
                            ? "border-hig-active bg-hig-active text-hig-ink-inverse"
                            : "border-hig-sep-strong"
                        }`}
                      >
                        {isSel && <Check className="h-4 w-4" strokeWidth={3} />}
                      </div>
                      <div className="min-w-0">
                        <div className="flex items-center gap-2.5">
                          <span
                            className={`rounded-full border px-2.5 py-0.5 font-mono text-[12px] font-bold ${
                              log.log_kind === "hoot"
                                ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                                : log.is_fms
                                  ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                                  : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                            }`}
                          >
                            {log.log_kind === "hoot"
                              ? "CTRE HOOT"
                              : log.is_fms
                                ? `${log.event_code} ${log.match_id}`
                                : "NO FMS"}
                          </span>
                          <span className="truncate font-mono text-[14px] text-hig-ink-primary">
                            {log.filename}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="ml-3 flex shrink-0 items-center gap-3">
                      <span className="font-mono text-[14px] font-semibold text-hig-ink-secondary hig-tabular">
                        {formatBytes(log.size_bytes)}
                      </span>
                      <span
                        className={`rounded-full border px-2.5 py-0.5 text-[12px] font-semibold ${
                          log.on_cart
                            ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                            : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-secondary"
                        }`}
                      >
                        {log.on_cart ? "On cart" : "New"}
                      </span>
                    </div>
                  </PressableButton>
                );
              })}
            </div>
          )}
        </div>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <PressableButton
            onClick={() => setShowStubs((v) => !v)}
            className={`h-[52px] rounded-hig-control border px-4 text-[14px] font-semibold ${
              showStubs
                ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
            }`}
          >
            {showStubs ? "Hide boot stubs (< 50 KB)" : "Show boot stubs (< 50 KB)"}
          </PressableButton>

          <PressableButton
            disabled={visibleSelectedLogs.length === 0}
            onClick={handleDownload}
            className="hig-btn-primary h-[52px] rounded-hig-control px-6 text-[16px] hig-tabular"
          >
            {`Copy selected (${visibleSelectedLogs.length}, ${formatBytes(totalSelectedBytes)})`}
          </PressableButton>
        </div>
      </div>
    </div>
  );
}
