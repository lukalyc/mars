import { useEffect, useState } from "react";
import { Check, RefreshCw, Upload, X } from "lucide-react";
import type { MediaClipItem } from "../types";
import { formatBytes } from "../utils";

interface Props {
  onClose: () => void;
  onDone: () => void;
}

export function PickMediaModal({ onClose, onDone }: Props) {
  const [clips, setClips] = useState<MediaClipItem[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);

  const loadClips = async () => {
    setLoading(true);
    try {
      const resp = await fetch("/api/media/clips");
      if (resp.ok) setClips(await resp.json());
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadClips();
  }, []);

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
    setUploading(true);
    try {
      await fetch("/api/media/download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ clip_ids: Array.from(selected) }),
      });
      onDone();
      onClose();
    } finally {
      setUploading(false);
    }
  };

  const handleManualFileUpload = async (file: File | undefined) => {
    if (!file) return;
    setUploading(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      await fetch("/api/media/upload", { method: "POST", body: fd });
      onDone();
      onClose();
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-scrim p-4">
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col rounded-lg border border-border-strong bg-surface p-4 text-left">
        <div className="mb-3 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-xl font-bold text-ink-primary">Field Video Clips</h2>
            <p className="text-sm text-ink-muted">
              Copy clips from a connected device or upload a local video file.
            </p>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={loadClips}
              aria-label="Refresh media clips"
              className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
            >
              <RefreshCw className={`h-6 w-6 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close media picker"
              className="flex h-12 w-12 items-center justify-center rounded-md border border-border-strong bg-surface-alt text-ink-primary active:bg-surface-hover"
            >
              <X className="h-6 w-6" />
            </button>
          </div>
        </div>

        <div className="flex-1 overflow-y-auto rounded-md border border-border-subtle bg-inset p-2">
          {clips.length === 0 && !loading ? (
            <div className="p-4 text-left text-sm text-ink-muted">
              No clips found on connected USB, ADB, or SD devices. Upload a video file below.
            </div>
          ) : (
            <div className="space-y-2">
              {clips.map((c) => {
                const isSel = selected.has(c.clip_id);
                return (
                  <button
                    key={c.clip_id}
                    type="button"
                    onClick={() => toggle(c.clip_id)}
                    className={`flex min-h-16 w-full items-center justify-between rounded-md border px-4 py-3 text-left ${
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
                        <div className="truncate font-semibold text-ink-primary">{c.filename}</div>
                        <div className="text-xs text-ink-muted">{c.device_label}</div>
                      </div>
                    </div>
                    <div className="ml-3 flex shrink-0 items-center gap-3">
                      <span className="text-sm text-ink-secondary">{formatBytes(c.size_bytes)}</span>
                      <span
                        className={`rounded-sm px-2 py-1 text-xs font-bold ${
                          c.on_cart
                            ? "border border-ok-border bg-ok-surface text-ok-text"
                            : "border border-border-subtle bg-surface-alt text-ink-secondary"
                        }`}
                      >
                        {c.on_cart ? "On cart" : "New"}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
          <label className="flex h-14 cursor-pointer items-center gap-2 rounded-md border border-border-strong bg-surface-alt px-4 text-sm font-bold text-ink-primary active:bg-surface-hover">
            <Upload className="h-5 w-5" />
            <span>Upload video file</span>
            <input
              type="file"
              accept="video/*"
              className="hidden"
              onChange={(e) => handleManualFileUpload(e.target.files?.[0])}
            />
          </label>

          <button
            type="button"
            disabled={selected.size === 0 || uploading}
            onClick={pullSelected}
            className="h-14 rounded-md bg-ok px-6 text-base font-black text-ink-inverse disabled:opacity-40 active:bg-ok-hover"
          >
            {uploading ? "Copying..." : `Copy selected (${selected.size})`}
          </button>
        </div>
      </div>
    </div>
  );
}
