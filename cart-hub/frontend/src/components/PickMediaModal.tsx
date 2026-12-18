import { useEffect, useState } from "react";
import { AlertTriangle, Check, RefreshCw, Upload, X } from "lucide-react";
import { apiJson, apiPost } from "../api";
import type { MediaClipItem } from "../types";
import { formatBytes } from "../utils";
import { PressableButton } from "./PressableButton";

interface Props {
  isDemo?: boolean;
  onClose: () => void;
  onDone: () => void;
}

export function PickMediaModal({ isDemo = false, onClose, onDone }: Props) {
  const [clips, setClips] = useState<MediaClipItem[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadClips = async () => {
    if (isDemo) {
      setClips([]);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await apiJson<MediaClipItem[]>(
        "/api/media/clips",
        undefined,
        "Could not load clips from connected media devices."
      );
      setClips(data);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Could not load clips from media devices."
      );
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadClips();
  }, [isDemo]);

  const toggle = (clipId: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(clipId)) next.delete(clipId);
      else next.add(clipId);
      return next;
    });
  };

  const pullSelected = async () => {
    if (selected.size === 0) return;
    if (isDemo) {
      onDone();
      onClose();
      return;
    }
    setUploading(true);
    setError(null);
    try {
      await apiPost(
        "/api/media/download",
        { clip_ids: Array.from(selected) },
        "Could not copy selected clips."
      );
      onDone();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not copy selected clips.");
    } finally {
      setUploading(false);
    }
  };

  const handleManualFileUpload = async (file: File | undefined) => {
    if (!file) return;
    if (isDemo) {
      onDone();
      onClose();
      return;
    }
    setUploading(true);
    setError(null);
    try {
      const fd = new FormData();
      fd.append("file", file);
      await apiPost("/api/media/upload", fd, "Could not upload video file.");
      onDone();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not upload video file.");
    } finally {
      setUploading(false);
    }
  };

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
              Field video clips
            </h2>
            <p className="text-[14px] text-hig-ink-secondary">
              Copy clips from a connected device or upload a local video file.
            </p>
          </div>
          <div className="flex gap-2.5">
            <PressableButton
              onClick={loadClips}
              aria-label="Refresh media clips"
              data-tip="Refresh clip list."
              className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface hig-tip"
            >
              <RefreshCw className={`h-5 w-5 ${loading ? "animate-spin" : ""}`} />
            </PressableButton>
            <PressableButton
              onClick={onClose}
              aria-label="Close media picker"
              data-tip="Close media picker."
              className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface hig-tip"
            >
              <X className="h-5 w-5" />
            </PressableButton>
          </div>
        </div>

        {error && (
          <div
            role="alert"
            className="mb-3 flex items-center gap-2.5 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-4 py-2.5 text-[13px] font-semibold text-hig-err-text"
          >
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        <div className="flex-1 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-2.5">
          {clips.length === 0 && !loading ? (
            <div className="p-4 text-left text-[14px] text-hig-ink-tertiary">
              No clips found on connected USB, ADB, or SD devices. Upload a video file below.
            </div>
          ) : (
            <div className="space-y-2">
              {clips.map((c) => {
                const isSel = selected.has(c.clip_id);
                return (
                  <PressableButton
                    key={c.clip_id}
                    pressedScale={0.99}
                    onClick={() => toggle(c.clip_id)}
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
                        <div className="truncate text-[15px] font-semibold text-hig-ink-primary">
                          {c.filename}
                        </div>
                        <div className="text-[12px] text-hig-ink-tertiary">{c.device_label}</div>
                      </div>
                    </div>
                    <div className="ml-3 flex shrink-0 items-center gap-3">
                      <span className="font-mono text-[14px] text-hig-ink-secondary hig-tabular">
                        {formatBytes(c.size_bytes)}
                      </span>
                      <span
                        className={`rounded-full border px-2.5 py-0.5 text-[12px] font-semibold ${
                          c.on_cart
                            ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                            : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-secondary"
                        }`}
                      >
                        {c.on_cart ? "On cart" : "New"}
                      </span>
                    </div>
                  </PressableButton>
                );
              })}
            </div>
          )}
        </div>

        <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
          <label className="hig-pressable hig-hover-surface flex h-[52px] cursor-pointer items-center gap-2.5 rounded-hig-control bg-hig-surface-raised px-5 text-[15px] font-semibold text-hig-ink-primary">
            <Upload className="h-5 w-5 text-hig-ink-secondary" />
            <span>Upload video file</span>
            <input
              type="file"
              accept="video/*"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.currentTarget.value = "";
                void handleManualFileUpload(file);
              }}
            />
          </label>

          <PressableButton
            disabled={selected.size === 0 || uploading}
            onClick={pullSelected}
            className="hig-btn-primary h-[52px] rounded-hig-control px-6 text-[16px] hig-tabular"
          >
            {uploading ? "Copying…" : `Copy selected (${selected.size})`}
          </PressableButton>
        </div>
      </div>
    </div>
  );
}
