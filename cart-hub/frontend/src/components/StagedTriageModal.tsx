import { useState } from "react";
import { AlertTriangle, Check, ChevronDown, ChevronUp, Clock, X } from "lucide-react";
import type { StagedRunGroup } from "../types";
import { formatBytes, formatMatchDisplayLabel, formatTime } from "../utils";
import { PressableButton } from "./PressableButton";

interface Props {
  runs: StagedRunGroup[];
  robotSafeToPowerOff: boolean;
  activeMatchLabel: string | null;
  activeEventCode: string;
  onAssignPaths: (
    relativePaths: string[],
    targetMode: "active" | "match" | "test" | "unsorted",
    options?: {
      matchLabel?: string;
      eventCode?: string;
      switchActiveMatch?: boolean;
      alsoMoveRecentFromBundleId?: string;
      alsoMoveRecentPaths?: string[];
    }
  ) => Promise<boolean | void>;
  onOpenCustomAssign: (relativePaths: string[], initialLabel: string) => void;
  onParkRemaining: () => Promise<boolean | void>;
  onClose: () => void;
}

function formatMatchTokens(text: string): string {
  return text.replace(/\bE(1[4-6])\b/gi, (_, n: string) =>
    formatMatchDisplayLabel(`E${n}`)
  );
}

export function StagedTriageModal({
  runs,
  robotSafeToPowerOff,
  activeMatchLabel,
  activeEventCode,
  onAssignPaths,
  onOpenCustomAssign,
  onParkRemaining,
  onClose,
}: Props) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [unchecked, setUnchecked] = useState<Set<string>>(new Set());
  const [rescueDisabled, setRescueDisabled] = useState<Set<string>>(new Set());
  const [busyGroup, setBusyGroup] = useState<string | null>(null);
  const [parking, setParking] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedPathsForGroup = (g: StagedRunGroup) =>
    g.files.map((f) => f.relative_path).filter((rel) => !unchecked.has(rel));

  const toggleFile = (rel: string) => {
    setUnchecked((prev) => {
      const next = new Set(prev);
      if (next.has(rel)) next.delete(rel);
      else next.add(rel);
      return next;
    });
  };

  const toggleRescue = (groupId: string) => {
    setRescueDisabled((prev) => {
      const next = new Set(prev);
      if (next.has(groupId)) next.delete(groupId);
      else next.add(groupId);
      return next;
    });
  };

  const handleAction = async (
    g: StagedRunGroup,
    mode: "active" | "match" | "test" | "unsorted",
    matchLabel?: string,
    switchActiveMatch = false
  ) => {
    const paths = selectedPathsForGroup(g);
    if (paths.length === 0) return;
    setBusyGroup(g.group_id);
    setError(null);
    try {
      const includeRescue =
        switchActiveMatch &&
        g.recent_active_files.length > 0 &&
        !rescueDisabled.has(g.group_id);
      await onAssignPaths(paths, mode, {
        matchLabel,
        eventCode: activeEventCode,
        switchActiveMatch,
        alsoMoveRecentFromBundleId: includeRescue
          ? g.recent_active_files[0].bundle_id
          : undefined,
        alsoMoveRecentPaths: includeRescue
          ? g.recent_active_files.map((r) => r.relative_path)
          : undefined,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not assign staged files.");
    } finally {
      setBusyGroup(null);
    }
  };

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[90vh] w-full max-w-3xl flex-col rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              Sort downloaded runs ({runs.length})
            </h2>
            <p className="text-[13px] text-hig-ink-secondary">
              {robotSafeToPowerOff ? (
                "All files are safely on Cart NVMe — robot is safe to power off."
              ) : (
                <span className="font-semibold text-hig-warn-text">
                  Transfers still in progress — do not power off the robot yet.
                </span>
              )}
              {activeMatchLabel
                ? ` Active Match: ${formatMatchDisplayLabel(activeMatchLabel)}${activeEventCode ? ` (${activeEventCode})` : ""}`
                : " Active Match: Unset"}
            </p>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Minimize triage modal"
            className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        {error && (
          <div
            role="alert"
            className="mb-3 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-4 py-2.5 text-[13px] font-semibold text-hig-err-text"
          >
            {error}
          </div>
        )}

        <div className="flex-1 space-y-3 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
          {runs.map((g) => {
            const selPaths = selectedPathsForGroup(g);
            const isExp = Boolean(expanded[g.group_id]);
            const isBusy = busyGroup === g.group_id;
            const rescueChecked = !rescueDisabled.has(g.group_id);
            const isBypassedFms =
              g.was_enabled !== true &&
              (g.files.some((f) => f.has_disabled_fms === true) ||
                (g.group_kind === "fms_match" && g.was_enabled === false));

            return (
              <div
                key={g.group_id}
                data-testid={`staged-run-card-${g.group_id}`}
                className={`rounded-hig-tile border p-4 ${
                  g.is_mismatch
                    ? "border-hig-warn-border bg-hig-warn-surface"
                    : "border-hig-sep-hairline bg-hig-surface-raised"
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      {g.is_mismatch && (
                        <AlertTriangle className="h-5 w-5 shrink-0 text-hig-warn" />
                      )}
                      <span className="text-[18px] font-bold text-hig-ink-primary">
                        {formatMatchTokens(g.title)}
                      </span>
                      {(g.replay_number ?? 0) > 0 && (
                        <span className="rounded-full border border-hig-sep-strong bg-hig-control px-2 py-0.5 font-mono text-[12px] font-bold text-hig-ink-primary hig-tabular">
                          R{g.replay_number}
                        </span>
                      )}
                      {g.suggested_match_label && (
                        <span className="rounded-full border border-hig-active-border bg-hig-active-surface px-2.5 py-0.5 font-mono text-[12px] font-bold text-hig-active-text">
                          {g.group_kind === "non_fms_run" ? "DS match" : "FMS"}:{" "}
                          {formatMatchDisplayLabel(g.suggested_match_label)}
                        </span>
                      )}
                      {g.was_enabled !== null && !isBypassedFms && (
                        <span
                          className={`rounded-full border px-2.5 py-0.5 text-[12px] font-semibold ${
                            g.was_enabled
                              ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                              : "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
                          }`}
                        >
                          {g.was_enabled
                            ? `Enabled ${Math.round(g.enabled_seconds ?? 0)}s`
                            : "Disabled only"}
                        </span>
                      )}
                    </div>

                    <div className="mt-1 flex flex-wrap items-center gap-3 text-[13px] text-hig-ink-secondary">
                      <span>{formatMatchTokens(g.reason)}</span>
                      {isBypassedFms && (
                        <span className="text-[12px] font-medium text-hig-ink-tertiary">
                          Bypassed / 0s
                        </span>
                      )}
                      {g.timestamp_utc && (
                        <span className="inline-flex items-center gap-1 font-mono text-[12px] text-hig-ink-tertiary">
                          <Clock className="h-3.5 w-3.5" />
                          {formatTime(g.timestamp_utc)}
                        </span>
                      )}
                      <span className="font-mono text-[12px] text-hig-ink-tertiary hig-tabular">
                        {selPaths.length}/{g.files.length} files · {formatBytes(g.total_bytes)}
                      </span>
                    </div>
                  </div>

                  <PressableButton
                    onClick={() =>
                      setExpanded((prev) => ({
                        ...prev,
                        [g.group_id]: !prev[g.group_id],
                      }))
                    }
                    className="flex h-12 min-h-[48px] items-center gap-1.5 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-3.5 text-[13px] font-semibold text-hig-ink-secondary hig-hover-surface"
                  >
                    <span>{isExp ? "Hide files" : "Files"}</span>
                    {isExp ? (
                      <ChevronUp className="h-4 w-4" />
                    ) : (
                      <ChevronDown className="h-4 w-4" />
                    )}
                  </PressableButton>
                </div>

                {g.is_mismatch && g.recent_active_files.length > 0 && (
                  <PressableButton
                    onClick={() => toggleRescue(g.group_id)}
                    className="mt-3 flex min-h-[48px] w-full items-center gap-2.5 rounded-hig-control border border-hig-warn-border bg-hig-inset px-3.5 py-2.5 text-left"
                  >
                    <span
                      className={`flex h-5 w-5 shrink-0 items-center justify-center rounded border ${
                        rescueChecked
                          ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                          : "border-hig-sep-strong"
                      }`}
                    >
                      {rescueChecked && <Check className="h-3.5 w-3.5" strokeWidth={3} />}
                    </span>
                    <span className="text-[13px] font-medium text-hig-ink-primary">
                      Also move{" "}
                      {g.recent_active_files.map((r) => r.original_filename).join(", ")} from{" "}
                      {formatMatchDisplayLabel(g.recent_active_files[0].bundle_display_name)} →{" "}
                      {g.suggested_match_label ? formatMatchDisplayLabel(g.suggested_match_label) : ""}
                    </span>
                  </PressableButton>
                )}

                {isExp && (
                  <div className="mt-3 space-y-1.5 rounded-hig-control border border-hig-sep-hairline bg-hig-inset p-2.5">
                    {g.files.map((f) => {
                      const isSel = !unchecked.has(f.relative_path);
                      return (
                        <PressableButton
                          key={f.relative_path}
                          onClick={() => toggleFile(f.relative_path)}
                          className="flex min-h-[48px] w-full items-center justify-between gap-2 rounded-hig-sm px-3 py-2.5 text-left hig-hover-row"
                        >
                          <div className="flex min-w-0 items-center gap-2.5">
                            <span
                              className={`flex h-5 w-5 shrink-0 items-center justify-center rounded border ${
                                isSel
                                  ? "border-hig-active bg-hig-active text-hig-ink-inverse"
                                  : "border-hig-sep-strong"
                              }`}
                            >
                              {isSel && <Check className="h-3.5 w-3.5" strokeWidth={3} />}
                            </span>
                            <span className="truncate font-mono text-[13px] text-hig-ink-primary">
                              {f.original_filename}
                            </span>
                          </div>
                          <span className="shrink-0 font-mono text-[12px] text-hig-ink-secondary hig-tabular">
                            {formatBytes(f.size_bytes)}
                          </span>
                        </PressableButton>
                      );
                    })}
                  </div>
                )}

                <div className="mt-3 flex flex-wrap items-center gap-2">
                  {g.suggested_match_label && (
                    <PressableButton
                      disabled={isBusy || parking || selPaths.length === 0}
                      onClick={() =>
                        handleAction(
                          g,
                          "match",
                          g.suggested_match_label ?? undefined,
                          !activeMatchLabel || g.is_mismatch
                        )
                      }
                      className="hig-btn-primary h-12 min-h-[48px] rounded-hig-control px-4 text-[14px]"
                    >
                      {!activeMatchLabel || g.is_mismatch
                        ? `Switch to ${formatMatchDisplayLabel(g.suggested_match_label)} & Save`
                        : `Send to ${formatMatchDisplayLabel(g.suggested_match_label)}`}
                    </PressableButton>
                  )}

                  {activeMatchLabel && !g.matches_active && (
                    <PressableButton
                      disabled={isBusy || parking || selPaths.length === 0}
                      onClick={() => handleAction(g, "active")}
                      className="h-12 min-h-[48px] rounded-hig-control border border-hig-active-border bg-hig-active-surface px-4 text-[14px] font-semibold text-hig-active-text"
                    >
                      Send to Active ({formatMatchDisplayLabel(activeMatchLabel)})
                    </PressableButton>
                  )}

                  <PressableButton
                    disabled={isBusy || parking || selPaths.length === 0}
                    onClick={() =>
                      onOpenCustomAssign(
                        selPaths,
                        g.suggested_match_label || activeMatchLabel || "Q1"
                      )
                    }
                    className="h-12 min-h-[48px] rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
                  >
                    Assign…
                  </PressableButton>

                  <PressableButton
                    disabled={isBusy || parking || selPaths.length === 0}
                    onClick={() => handleAction(g, "test")}
                    className="h-12 min-h-[48px] rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 text-[14px] font-semibold text-hig-ink-secondary hig-hover-surface"
                  >
                    Test Run
                  </PressableButton>

                  <PressableButton
                    disabled={isBusy || parking || selPaths.length === 0}
                    onClick={() => handleAction(g, "unsorted")}
                    className="h-12 min-h-[48px] rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-4 text-[14px] font-medium text-hig-ink-secondary hig-hover-surface"
                  >
                    Park in Unsorted
                  </PressableButton>
                </div>
              </div>
            );
          })}
        </div>

        <div className="mt-4 flex items-center justify-between gap-3">
          <PressableButton
            disabled={parking || busyGroup !== null}
            onClick={async () => {
              setParking(true);
              setError(null);
              try {
                const ok = await onParkRemaining();
                if (ok !== false) {
                  onClose();
                }
              } catch (err) {
                setError(
                  err instanceof Error ? err.message : "Could not park remaining staged runs."
                );
              } finally {
                setParking(false);
              }
            }}
            className="h-12 min-h-[48px] rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-secondary hig-hover-surface disabled:opacity-60"
          >
            {parking ? "Parking…" : "Park Remaining in Unsorted & Close"}
          </PressableButton>

          <PressableButton
            onClick={onClose}
            className="hig-btn-secondary h-12 rounded-hig-control px-5 text-[14px]"
          >
            Decide Later
          </PressableButton>
        </div>
      </div>
    </div>
  );
}
