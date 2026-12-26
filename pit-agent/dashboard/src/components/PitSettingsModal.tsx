import { useEffect, useRef, useState } from "react";
import {
  Archive,
  Check,
  CircleAlert,
  CircleCheck,
  CloudUpload,
  Download,
  ExternalLink,
  Network,
  Power,
  RefreshCw,
  Sparkles,
  X,
} from "lucide-react";
import { apiPost, apiPut } from "../api";
import { PressableButton } from "../motion/spring";
import {
  getParallaxEnabled,
  getSkyEventsEnabled,
  setParallaxEnabled,
  setSkyEventsEnabled,
} from "../sky";

export interface PitConfigPayload {
  team_number: number;
  archive_root: string;
  cart_hub_url: string | null;
  rclone_enabled: boolean;
  rclone_remote: string;
  rclone_root_folder: string;
  advantagescope_exe: string | null;
  resolved_advantagescope_exe?: string | null;
  doglog_studio_exe?: string | null;
  resolved_doglog_studio_exe?: string | null;
}

interface PitSettingsModalProps {
  isDemo?: boolean;
  unsortedFileCount: number;
  rclonePath?: string | null;
  onClose: () => void;
  onOpenUnsortedVault: () => void;
  onRestartPitAgent?: () => Promise<void> | void;
  onConfigSaved?: (msg: string) => void;
}

function SettingsSwitch({
  checked,
  label,
  description,
  testId,
  disabled = false,
  onToggle,
}: {
  checked: boolean;
  label: string;
  description: string;
  testId: string;
  disabled?: boolean;
  onToggle: () => void;
}) {
  return (
    <PressableButton
      role="switch"
      aria-checked={checked}
      aria-label={`${label}, ${checked ? "on" : "off"}`}
      data-testid={testId}
      disabled={disabled}
      pressedScale={0.99}
      onClick={onToggle}
      className={`flex w-full items-center justify-between gap-4 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-3 text-left disabled:cursor-not-allowed disabled:opacity-60 ${
        disabled ? "" : "hig-hover-row"
      }`}
    >
      <div className="min-w-0">
        <div className="text-[14px] font-semibold text-hig-ink-primary">{label}</div>
        <div className="text-[12px] text-hig-ink-tertiary">{description}</div>
      </div>
      <div className="flex shrink-0 items-center gap-2.5">
        <span
          className={`min-w-[24px] text-right text-[13px] font-semibold ${
            checked ? "text-hig-ok-text" : "text-hig-ink-tertiary"
          }`}
        >
          {checked ? "On" : "Off"}
        </span>
        <span
          aria-hidden="true"
          className={`relative inline-flex h-7 w-12 items-center rounded-full border transition-colors duration-150 ${
            checked
              ? "border-hig-ok bg-hig-ok"
              : "border-hig-sep-strong bg-hig-control"
          }`}
        >
          <span
            className="inline-block h-5 w-5 rounded-full bg-white shadow-sm transition-transform duration-150"
            style={{
              transform: `translate3d(${checked ? 22 : 3}px, 0, 0)`,
            }}
          />
        </span>
      </div>
    </PressableButton>
  );
}

export function PitSettingsModal({
  isDemo = false,
  unsortedFileCount,
  rclonePath = null,
  onClose,
  onOpenUnsortedVault,
  onRestartPitAgent,
  onConfigSaved,
}: PitSettingsModalProps) {
  const [parallax, setParallax] = useState<boolean>(() => getParallaxEnabled());
  const [skyEvents, setSkyEvents] = useState<boolean>(() => getSkyEventsEnabled());
  const [loading, setLoading] = useState(!isDemo);
  const [saving, setSaving] = useState(false);
  const [recheckingRclone, setRecheckingRclone] = useState(false);
  const [confirmRestart, setConfirmRestart] = useState(false);
  const [restarting, setRestarting] = useState(false);

  const [archiveRoot, setArchiveRoot] = useState("C:\\FRC_MatchData");
  const [ascopeInput, setAscopeInput] = useState("");
  const [resolvedAscope, setResolvedAscope] = useState<string | null>(null);
  const [doglogInput, setDoglogInput] = useState("");
  const [resolvedDoglog, setResolvedDoglog] = useState<string | null>(null);
  const [downloadingDiagnostics, setDownloadingDiagnostics] = useState(false);
  const [resolvedRclonePath, setResolvedRclonePath] = useState<string | null>(rclonePath);
  const [cartHubUrl, setCartHubUrl] = useState("");
  const [rcloneEnabled, setRcloneEnabled] = useState(true);
  const [rcloneRemote, setRcloneRemote] = useState("team118-gdrive:");
  const [rcloneRootFolder, setRcloneRootFolder] = useState("FRC_MatchData");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const userMutatedRcloneRef = useRef(false);

  useEffect(() => {
    if (rclonePath) setResolvedRclonePath(rclonePath);
  }, [rclonePath]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  useEffect(() => {
    if (isDemo) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const [cfgRes, diagRes] = await Promise.all([
          fetch("/api/config"),
          fetch("/api/diagnostics"),
        ]);
        if (cfgRes.ok && !cancelled) {
          const cfg: PitConfigPayload = await cfgRes.json();
          setArchiveRoot(cfg.archive_root || "C:\\FRC_MatchData");
          setAscopeInput(cfg.advantagescope_exe || "");
          setResolvedAscope(cfg.resolved_advantagescope_exe ?? null);
          setDoglogInput(cfg.doglog_studio_exe || "");
          setResolvedDoglog(cfg.resolved_doglog_studio_exe ?? null);
          setCartHubUrl(cfg.cart_hub_url || "");
          if (!userMutatedRcloneRef.current) {
            setRcloneEnabled(Boolean(cfg.rclone_enabled));
          }
          setRcloneRemote(cfg.rclone_remote || "team118-gdrive:");
          setRcloneRootFolder(cfg.rclone_root_folder || "FRC_MatchData");
        }
        if (diagRes.ok && !cancelled) {
          const diag = await diagRes.json();
          if (diag.advantagescope_exe) {
            setResolvedAscope(diag.advantagescope_exe);
          }
          if (diag.doglog_studio_exe !== undefined) {
            setResolvedDoglog(diag.doglog_studio_exe ?? null);
          }
          if (diag.rclone_path !== undefined) {
            setResolvedRclonePath(diag.rclone_path ?? null);
          }
        }
      } catch {
        if (!cancelled) setErrorMsg("Could not load Pit settings from backend.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isDemo]);

  const saveConfigPatch = async (patch: Record<string, unknown>, message: string) => {
    if (isDemo) {
      if ("advantagescope_exe" in patch) {
        const nextPath = String(patch.advantagescope_exe ?? "");
        setAscopeInput(nextPath);
        setResolvedAscope(nextPath || "AdvantageScope (demo)");
      }
      if ("doglog_studio_exe" in patch) {
        const nextPath = String(patch.doglog_studio_exe ?? "");
        setDoglogInput(nextPath);
        setResolvedDoglog(nextPath || null);
      }
      if ("rclone_enabled" in patch) {
        setRcloneEnabled(Boolean(patch.rclone_enabled));
      }
      onConfigSaved?.(message);
      return;
    }
    if ("rclone_enabled" in patch) {
      userMutatedRcloneRef.current = true;
    }
    setSaving(true);
    setErrorMsg(null);
    try {
      const updated = await apiPut<PitConfigPayload>(
        "/api/config",
        patch,
        "Failed to save settings"
      );
      // Only synchronize fields included in the saved patch so saving one section
      // (e.g., AdvantageScope) never overwrites dirty edits in another section.
      if ("advantagescope_exe" in patch) {
        setAscopeInput(updated.advantagescope_exe || "");
        setResolvedAscope(updated.resolved_advantagescope_exe ?? null);
      }
      if ("doglog_studio_exe" in patch) {
        setDoglogInput(updated.doglog_studio_exe || "");
        setResolvedDoglog(updated.resolved_doglog_studio_exe ?? null);
      }
      if ("cart_hub_url" in patch) {
        setCartHubUrl(updated.cart_hub_url || "");
      }
      if ("rclone_enabled" in patch) {
        setRcloneEnabled(Boolean(updated.rclone_enabled));
      }
      if ("rclone_remote" in patch) {
        setRcloneRemote(updated.rclone_remote || "team118-gdrive:");
      }
      if ("rclone_root_folder" in patch) {
        setRcloneRootFolder(updated.rclone_root_folder || "FRC_MatchData");
      }
      onConfigSaved?.(message);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Could not reach Pit Agent backend"
      );
    } finally {
      setSaving(false);
    }
  };

  const handleDownloadDiagnostics = async () => {
    setDownloadingDiagnostics(true);
    setErrorMsg(null);
    try {
      let payload: Record<string, unknown>;
      if (isDemo) {
        payload = { service: "pit-agent", demo: true, archive_root: archiveRoot };
      } else {
        const resp = await fetch("/api/diagnostics/bundle");
        if (!resp.ok) {
          throw new Error(`Failed to fetch diagnostics (HTTP ${resp.status})`);
        }
        payload = (await resp.json()) as Record<string, unknown>;
      }
      const blob = new Blob([JSON.stringify(payload, null, 2)], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const stamp = new Date().toISOString().replace(/[:.]/g, "-");
      const a = document.createElement("a");
      a.href = url;
      a.download = `mars-pit-diagnostics-${stamp}.json`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      onConfigSaved?.("Downloaded Pit diagnostics JSON");
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Could not download diagnostics JSON"
      );
    } finally {
      setDownloadingDiagnostics(false);
    }
  };

  const handleRecheckRclone = async () => {
    if (isDemo) {
      onConfigSaved?.("rclone online and ready (demo)");
      return;
    }
    setRecheckingRclone(true);
    setErrorMsg(null);
    try {
      const data = await apiPost<{ rclone_available?: boolean; rclone_path?: string | null }>(
        "/api/diagnostics/recheck",
        undefined,
        "Failed to recheck rclone"
      );
      if (data.rclone_path !== undefined) {
        setResolvedRclonePath(data.rclone_path ?? null);
      }
      onConfigSaved?.(
        data.rclone_available
          ? "rclone online and ready"
          : "rclone not found on PATH or config"
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to recheck rclone");
    } finally {
      setRecheckingRclone(false);
    }
  };

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-label="Pit Settings"
        className="hig-modal-sheet flex max-h-[88vh] w-full max-w-2xl flex-col overflow-hidden rounded-hig-card border border-hig-sep-subtle hig-glass text-left"
      >
        <div className="flex shrink-0 items-center justify-between gap-3 border-b border-hig-sep-hairline px-6 py-4">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              Pit settings
            </h2>
            <p className="text-[13px] text-hig-ink-secondary">
              Display preferences, AdvantageScope path, and sync configuration.
            </p>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Close settings"
            className="flex h-11 w-11 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        {errorMsg && (
          <div
            role="alert"
            className="mx-6 mt-4 shrink-0 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-4 py-2.5 text-[13px] text-hig-err-text"
          >
            {errorMsg}
          </div>
        )}

        <div className="hig-scroll-clean flex-1 space-y-5 overflow-y-auto p-6">

          {/* Display */}
          <section className="space-y-2.5">
            <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              <Sparkles className="h-3.5 w-3.5" />
              <span>Display</span>
            </div>
            <SettingsSwitch
              checked={parallax}
              label="Starfield parallax"
              description="Mouse-tracking depth on the background starfield (saved per browser)."
              testId="pit-toggle-parallax"
              onToggle={() => {
                const next = !parallax;
                setParallaxEnabled(next);
                setParallax(next);
              }}
            />
            <SettingsSwitch
              checked={skyEvents}
              label="Shooting stars & satellites"
              description="Occasional animated meteors and satellites behind the dashboard."
              testId="pit-toggle-sky-events"
              onToggle={() => {
                const next = !skyEvents;
                setSkyEventsEnabled(next);
                setSkyEvents(next);
              }}
            />
          </section>

          {/* AdvantageScope */}
          <section className="space-y-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
                <ExternalLink className="h-3.5 w-3.5" />
                <span>AdvantageScope Desktop</span>
              </div>
              <span
                className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 font-mono text-[11px] font-bold ${
                  resolvedAscope
                    ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                    : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                }`}
              >
                {resolvedAscope ? (
                  <CircleCheck className="h-3 w-3 text-hig-ok" />
                ) : (
                  <CircleAlert className="h-3 w-3 text-hig-warn" />
                )}
                <span>{resolvedAscope ? "Detected" : "Not found"}</span>
              </span>
            </div>

            <div className="truncate font-mono text-[12px] text-hig-ink-secondary">
              {loading
                ? "Checking installation…"
                : resolvedAscope || "Not auto-detected — enter folder or AdvantageScope.exe path below"}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                value={ascopeInput}
                onChange={(e) => setAscopeInput(e.target.value)}
                placeholder="Path to AdvantageScope.exe (leave blank to auto-detect)"
                className="h-10 min-w-[220px] flex-1 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active"
              />
              <PressableButton
                disabled={saving}
                onClick={() =>
                  saveConfigPatch(
                    { advantagescope_exe: ascopeInput },
                    "Saved AdvantageScope path"
                  )
                }
                className="hig-btn-primary h-10 rounded-hig-control px-4 text-[13px]"
              >
                Save
              </PressableButton>
              <PressableButton
                disabled={saving}
                onClick={() =>
                  saveConfigPatch(
                    { advantagescope_exe: "" },
                    "Auto-detecting AdvantageScope"
                  )
                }
                className="h-10 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                Auto-detect
              </PressableButton>
            </div>
          </section>

          {/* DogLog Studio (Optional) */}
          <section className="space-y-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
                <ExternalLink className="h-3.5 w-3.5" />
                <span>DogLog Studio Desktop (Optional)</span>
              </div>
              <span
                data-testid="pit-doglog-status"
                className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 font-mono text-[11px] font-bold ${
                  resolvedDoglog
                    ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                    : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-tertiary"
                }`}
              >
                {resolvedDoglog ? (
                  <CircleCheck className="h-3 w-3 text-hig-ok" />
                ) : (
                  <CircleAlert className="h-3 w-3 text-hig-ink-tertiary" />
                )}
                <span>{resolvedDoglog ? "Ready" : "Not found"}</span>
              </span>
            </div>

            <div className="truncate font-mono text-[12px] text-hig-ink-secondary">
              {loading
                ? "Checking installation…"
                : resolvedDoglog || "Optional — enter folder or DogLog Studio.exe path for .wpilog / .wpilogxz launch"}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                data-testid="pit-doglog-path-input"
                value={doglogInput}
                onChange={(e) => setDoglogInput(e.target.value)}
                placeholder="Path to DogLog Studio.exe (leave blank to auto-detect)"
                className="h-10 min-w-[220px] flex-1 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active"
              />
              <PressableButton
                disabled={saving}
                data-testid="pit-doglog-save"
                onClick={() =>
                  saveConfigPatch(
                    { doglog_studio_exe: doglogInput },
                    "Saved DogLog Studio path"
                  )
                }
                className="hig-btn-primary h-10 rounded-hig-control px-4 text-[13px]"
              >
                Save path
              </PressableButton>
              <PressableButton
                disabled={saving}
                data-testid="pit-doglog-autodetect"
                onClick={() =>
                  saveConfigPatch(
                    { doglog_studio_exe: "" },
                    "Auto-detecting DogLog Studio"
                  )
                }
                className="h-10 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                Auto-detect
              </PressableButton>
            </div>
          </section>

          {/* Sync & Cloud */}
          <section className="space-y-3 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4">
            <div className="flex items-center gap-2 text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              <Network className="h-3.5 w-3.5" />
              <span>Cart Link &amp; Google Shared Drive</span>
            </div>

            <div className="space-y-1">
              <label className="block text-[12px] font-medium text-hig-ink-secondary">
                Static Cart Hub URL (optional, blank uses mDNS + 10.TE.AM.250)
              </label>
              <input
                type="text"
                value={cartHubUrl}
                onChange={(e) => setCartHubUrl(e.target.value)}
                placeholder="http://<cart-hub-ip>:8080"
                className="h-10 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active"
              />
            </div>

            <SettingsSwitch
              checked={rcloneEnabled}
              label="Google Shared Drive auto-upload"
              description="Upload verified match bundles to Drive via rclone."
              testId="pit-toggle-rclone"
              disabled={saving || loading}
              onToggle={() => {
                const next = !rcloneEnabled;
                void saveConfigPatch(
                  { rclone_enabled: next },
                  next
                    ? "Enabled Google Shared Drive auto-upload"
                    : "Disabled Google Shared Drive auto-upload"
                );
              }}
            />

            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="block text-[12px] font-medium text-hig-ink-secondary">
                  rclone remote
                </label>
                <input
                  type="text"
                  value={rcloneRemote}
                  onChange={(e) => setRcloneRemote(e.target.value)}
                  className="h-10 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active"
                />
              </div>
              <div className="space-y-1">
                <label className="block text-[12px] font-medium text-hig-ink-secondary">
                  Drive root folder
                </label>
                <input
                  type="text"
                  value={rcloneRootFolder}
                  onChange={(e) => setRcloneRootFolder(e.target.value)}
                  className="h-10 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active"
                />
              </div>
            </div>

            <div
              data-testid="pit-rclone-path"
              className="truncate font-mono text-[12px] text-hig-ink-secondary"
            >
              rclone binary:{" "}
              {loading
                ? "Checking…"
                : resolvedRclonePath || "Not detected on PATH"}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <PressableButton
                disabled={recheckingRclone}
                onClick={handleRecheckRclone}
                className="flex h-10 items-center gap-1.5 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                <CloudUpload className="h-4 w-4 text-hig-ink-secondary" />
                <RefreshCw className={`h-3.5 w-3.5 ${recheckingRclone ? "animate-spin" : ""}`} />
                <span>Recheck rclone</span>
              </PressableButton>

              <PressableButton
                disabled={saving}
                onClick={() =>
                  saveConfigPatch(
                    {
                      cart_hub_url: cartHubUrl,
                      rclone_enabled: rcloneEnabled,
                      rclone_remote: rcloneRemote,
                      rclone_root_folder: rcloneRootFolder,
                    },
                    "Saved sync & Drive settings"
                  )
                }
                className="flex h-10 items-center gap-1.5 rounded-hig-control hig-btn-primary px-4 text-[13px]"
              >
                <Check className="h-4 w-4" />
                <span>{saving ? "Saving…" : "Save sync settings"}</span>
              </PressableButton>
            </div>
          </section>

          {/* Maintenance */}
          <section className="space-y-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4">
            <div className="text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              Archive &amp; Service
            </div>
            <div className="truncate font-mono text-[12px] text-hig-ink-secondary">
              Local archive: {archiveRoot}
            </div>
            <div className="flex flex-wrap items-center gap-2.5 pt-1">
              <PressableButton
                onClick={() => {
                  onClose();
                  onOpenUnsortedVault();
                }}
                className="flex h-10 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
              >
                <Archive className="h-4 w-4 text-hig-ink-secondary" />
                <span>
                  Unsorted vault ({unsortedFileCount} file{unsortedFileCount === 1 ? "" : "s"})
                </span>
              </PressableButton>

              <PressableButton
                disabled={downloadingDiagnostics}
                data-testid="pit-download-diagnostics"
                onClick={handleDownloadDiagnostics}
                className="flex h-10 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface disabled:opacity-60"
              >
                <Download className="h-4 w-4 text-hig-ink-secondary" />
                <span>
                  {downloadingDiagnostics ? "Exporting…" : "Download diagnostics JSON"}
                </span>
              </PressableButton>

              {onRestartPitAgent &&
                (confirmRestart ? (
                  <div className="flex items-center gap-2">
                    <PressableButton
                      onClick={async () => {
                        setRestarting(true);
                        setConfirmRestart(false);
                        try {
                          await onRestartPitAgent();
                        } finally {
                          setRestarting(false);
                        }
                      }}
                      disabled={restarting}
                      className="flex h-10 items-center gap-1.5 rounded-hig-control bg-hig-alert px-3.5 text-[13px] font-bold text-hig-ink-primary"
                    >
                      <Power className="h-4 w-4" />
                      <span>{restarting ? "Restarting…" : "Confirm restart"}</span>
                    </PressableButton>
                    <PressableButton
                      onClick={() => setConfirmRestart(false)}
                      className="h-10 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-secondary"
                    >
                      Cancel
                    </PressableButton>
                  </div>
                ) : (
                  <PressableButton
                    onClick={() => setConfirmRestart(true)}
                    className="flex h-10 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                  >
                    <Power className="h-4 w-4 text-hig-ink-secondary" />
                    <span>Restart Pit Agent</span>
                  </PressableButton>
                ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}
