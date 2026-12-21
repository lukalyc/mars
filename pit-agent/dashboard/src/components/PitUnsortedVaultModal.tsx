import { useEffect, useState } from "react";
import { AlertTriangle, Check, ExternalLink, FolderOpen, RefreshCw, Trash2, X } from "lucide-react";
import { apiJson } from "../api";
import { PressableButton } from "../motion/spring";
import { formatBytes, formatTime, type MatchManifest } from "../types";

interface Props {
  isDemo?: boolean;
  onClose: () => void;
  onMoveFiles: (bundle: MatchManifest, relativePaths: string[]) => void;
  onOpenAdvantageScope: (bundleId: string) => void;
  onOpenDoglogStudio?: (bundleId: string) => void;
  onOpenFolder: (bundleId: string) => void;
  onDeleteBundle: (bundleId: string) => Promise<boolean | void>;
  advantagescopeAvailable?: boolean;
  doglogStudioAvailable?: boolean;
}

export function PitUnsortedVaultModal({
  isDemo = false,
  onClose,
  onMoveFiles,
  onOpenAdvantageScope,
  onOpenDoglogStudio,
  onOpenFolder,
  onDeleteBundle,
  advantagescopeAvailable = true,
  doglogStudioAvailable = false,
}: Props) {
  const [bundles, setBundles] = useState<MatchManifest[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedByBundle, setSelectedByBundle] = useState<Record<string, Set<string>>>({});
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadUnsorted = async () => {
    setConfirmDeleteId(null);
    if (isDemo) {
      setBundles([]);
      setError(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await apiJson<MatchManifest[]>(
        "/api/unsorted",
        undefined,
        "Could not load unsorted vault."
      );
      setBundles(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load unsorted vault.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadUnsorted();
  }, [isDemo]);

  const toggleFile = (bundleId: string, rel: string) => {
    setSelectedByBundle((prev) => {
      const cur = new Set(prev[bundleId] ?? []);
      if (cur.has(rel)) cur.delete(rel);
      else cur.add(rel);
      return { ...prev, [bundleId]: cur };
    });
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
              Unsorted vault
            </h2>
            <p className="text-[13px] text-hig-ink-secondary">
              Synced locally from Cart Hub. Never uploaded to Google Shared Drive unless assigned to a match.
            </p>
          </div>
          <div className="flex gap-2">
            <PressableButton
              onClick={loadUnsorted}
              aria-label="Refresh unsorted vault"
              className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            >
              <RefreshCw className={`h-5 w-5 ${loading ? "animate-spin" : ""}`} />
            </PressableButton>
            <PressableButton
              onClick={onClose}
              aria-label="Close unsorted vault"
              className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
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

        <div className="flex-1 space-y-3 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
          {bundles.length === 0 && !loading ? (
            <div className="p-6 text-center text-[14px] text-hig-ink-tertiary">
              Unsorted vault is empty.
            </div>
          ) : (
            bundles.map((b) => {
              const sel = selectedByBundle[b.bundle_id] ?? new Set<string>();
              const hasLog = b.files.some(
                (f) => f.category === "robot_log" || f.category === "hoot_log"
              );
              const hasRobotLog = b.files.some((f) => f.category === "robot_log");
              const confirmingDelete = confirmDeleteId === b.bundle_id;
              const isDeleting = deletingId === b.bundle_id;
              return (
                <div
                  key={b.bundle_id}
                  className="rounded-hig-tile border border-hig-sep-hairline bg-hig-surface-raised p-4"
                >
                  <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className="text-[16px] font-bold text-hig-ink-primary">
                        {b.display_name}
                      </div>
                      <div className="font-mono text-[12px] text-hig-ink-tertiary">
                        {b.files.length} files · Updated {formatTime(b.updated_at)}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {hasLog && (
                        <PressableButton
                          disabled={!advantagescopeAvailable || isDeleting}
                          onClick={() => onOpenAdvantageScope(b.bundle_id)}
                          title={
                            !advantagescopeAvailable
                              ? "AdvantageScope not found — configure path in Pit Settings"
                              : "Open in AdvantageScope"
                          }
                          className={`flex h-12 min-h-[48px] items-center gap-1.5 rounded-hig-control border px-3.5 text-[13px] font-semibold ${
                            !advantagescopeAvailable
                              ? "cursor-not-allowed border-hig-sep-hairline bg-disabled-bg text-disabled-fg"
                              : "border-hig-sep-subtle bg-hig-inset text-hig-ink-primary hig-hover-surface"
                          }`}
                        >
                          <ExternalLink className="h-4 w-4" />
                          <span>AdvantageScope</span>
                        </PressableButton>
                      )}
                      {doglogStudioAvailable && onOpenDoglogStudio && hasRobotLog && (
                        <PressableButton
                          disabled={isDeleting}
                          onClick={() => onOpenDoglogStudio(b.bundle_id)}
                          title="Open .wpilog in DogLog Studio"
                          className="flex h-12 min-h-[48px] items-center gap-1.5 rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                        >
                          <ExternalLink className="h-4 w-4" />
                          <span>DogLog Studio</span>
                        </PressableButton>
                      )}
                      <PressableButton
                        disabled={isDeleting}
                        onClick={() => onOpenFolder(b.bundle_id)}
                        className="flex h-12 min-h-[48px] items-center gap-1.5 rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                      >
                        <FolderOpen className="h-4 w-4" />
                        <span>Folder</span>
                      </PressableButton>
                      <PressableButton
                        disabled={isDeleting}
                        onClick={() =>
                          onMoveFiles(
                            b,
                            sel.size > 0
                              ? Array.from(sel)
                              : b.files.map((f) => f.relative_path)
                          )
                        }
                        className="hig-btn-primary h-12 min-h-[48px] rounded-hig-control px-4 text-[14px]"
                      >
                        {sel.size > 0 ? `Assign (${sel.size})` : "Assign all"}
                      </PressableButton>
                      <div className="ml-2 flex items-center gap-2 border-l border-hig-sep-hairline pl-4">
                        {confirmingDelete ? (
                          <div
                            data-testid={`pit-confirm-delete-row-${b.bundle_id}`}
                            className="flex flex-wrap items-center gap-2 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-3 py-1.5"
                          >
                            <span className="text-[13px] font-semibold text-hig-err-text">
                              Delete permanently?
                            </span>
                            <PressableButton
                              disabled={isDeleting}
                              onClick={() => setConfirmDeleteId(null)}
                              className="flex h-12 min-h-[48px] items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                            >
                              Cancel
                            </PressableButton>
                            <PressableButton
                              disabled={isDeleting}
                              onClick={async () => {
                                setDeletingId(b.bundle_id);
                                setError(null);
                                try {
                                  const ok = await onDeleteBundle(b.bundle_id);
                                  if (ok !== false) {
                                    setConfirmDeleteId(null);
                                    await loadUnsorted();
                                  }
                                } catch (err) {
                                  setError(
                                    err instanceof Error
                                      ? err.message
                                      : "Could not delete unsorted bundle."
                                  );
                                } finally {
                                  setDeletingId(null);
                                }
                              }}
                              className="flex h-12 min-h-[48px] items-center justify-center rounded-hig-control bg-hig-alert px-4 text-[13px] font-bold text-hig-ink-primary"
                            >
                              {isDeleting ? "Deleting…" : "Confirm Delete"}
                            </PressableButton>
                          </div>
                        ) : (
                          <PressableButton
                            disabled={isDeleting}
                            onClick={() => setConfirmDeleteId(b.bundle_id)}
                            aria-label={`Delete ${b.display_name}`}
                            className="flex h-12 w-12 min-h-[48px] min-w-[48px] items-center justify-center rounded-hig-control border border-hig-sep-hairline bg-hig-inset text-hig-ink-tertiary hig-hover-surface"
                          >
                            <Trash2 className="h-5 w-5" />
                          </PressableButton>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="space-y-1">
                    {b.files.map((f) => {
                      const checked = sel.has(f.relative_path);
                      return (
                        <PressableButton
                          key={f.relative_path}
                          onClick={() => toggleFile(b.bundle_id, f.relative_path)}
                          className="flex min-h-[48px] w-full items-center justify-between gap-2 rounded-hig-sm px-3 py-2.5 text-left hig-hover-row"
                        >
                          <div className="flex min-w-0 items-center gap-2.5">
                            <span
                              className={`flex h-5 w-5 shrink-0 items-center justify-center rounded border ${
                                checked
                                  ? "border-hig-active bg-hig-active text-hig-ink-inverse"
                                  : "border-hig-sep-strong"
                              }`}
                            >
                              {checked && <Check className="h-3.5 w-3.5" strokeWidth={3} />}
                            </span>
                            <div className="min-w-0">
                              <div className="truncate font-mono text-[13px] text-hig-ink-primary">
                                {f.original_filename}
                              </div>
                              {f.sort_reason && (
                                <div className="truncate text-[11px] text-hig-ink-tertiary">
                                  {f.sort_reason}
                                </div>
                              )}
                            </div>
                          </div>
                          <span className="shrink-0 font-mono text-[12px] text-hig-ink-tertiary hig-tabular">
                            {formatBytes(f.size_bytes)}
                          </span>
                        </PressableButton>
                      );
                    })}
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
