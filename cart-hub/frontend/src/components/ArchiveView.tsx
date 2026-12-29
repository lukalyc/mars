import { useRef, useState } from "react";
import {
  AlertTriangle,
  ChevronRight,
  CircleCheck,
  FolderOpen,
  RefreshCw,
} from "lucide-react";
import { useHasOverflow, useRubberBand } from "../hooks/useSmartScroll";
import type { BundleFileEntry, MatchManifest } from "../types";
import { formatBytes, formatMatchDisplayLabel, formatTime, needsLimelightConversion } from "../utils";
import { PressableButton } from "./PressableButton";

interface ArchiveViewProps {
  bundles: MatchManifest[];
  selectedBundleId: string | null;
  onSelectBundle: (bundle: MatchManifest) => void;
  onOpenBundleDetail: (bundle: MatchManifest) => void;
  onRefresh: () => void;
  freeGb: number | null;
  pendingPitCount: number;
  refreshing?: boolean;
}

function summarizeBundle(b: MatchManifest): string {
  const wpilog = b.files.filter((f) => f.category === "robot_log").length;
  const hoot = b.files.filter((f) => f.category === "hoot_log").length;
  const ll = b.files.filter((f) => f.category === "limelight_video").length;
  const fv = b.files.filter((f) => f.category === "field_video");
  const fvBytes = fv.reduce((s, f) => s + f.size_bytes, 0);

  const parts: string[] = [];
  if (wpilog > 0) parts.push(wpilog > 1 ? `${wpilog} WPILib` : "WPILib");
  if (hoot > 0) parts.push(hoot > 1 ? `${hoot} Hoot` : "Hoot");
  if (ll > 0) parts.push(`${ll} LL`);
  if (fv.length > 0) {
    parts.push(
      parts.length === 0
        ? `Field video only · ${formatBytes(fvBytes)}`
        : `${formatBytes(fvBytes)} video`
    );
  }
  return parts.length > 0 ? parts.join(" · ") : `${b.files.length} files saved`;
}

function formatManifestRows(files: BundleFileEntry[]) {
  const rows: { key: string; name: string; kind: string; sizeBytes: number }[] = [];

  const wpilogs = files.filter((f) => f.category === "robot_log");
  if (wpilogs.length > 0) {
    rows.push({
      key: "robot_log",
      name: "Robot telemetry",
      kind: wpilogs.length > 1 ? `${wpilogs.length} files (.wpilog)` : ".wpilog",
      sizeBytes: wpilogs.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  const hoots = files.filter((f) => f.category === "hoot_log");
  if (hoots.length > 0) {
    rows.push({
      key: "hoot_log",
      name: "CANivore log",
      kind: hoots.length > 1 ? `${hoots.length} files (.hoot)` : "CTRE .hoot",
      sizeBytes: hoots.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  const dsLogs = files.filter((f) => f.category === "ds_log");
  if (dsLogs.length > 0) {
    const hasWpilog = dsLogs.some((f) => {
      const lower = f.original_filename.toLowerCase();
      return lower.endsWith(".wpilog") || lower.endsWith(".wpilogxz");
    });
    const hasLegacy = dsLogs.some((f) => {
      const lower = f.original_filename.toLowerCase();
      return lower.endsWith(".dslog") || lower.endsWith(".dsevents");
    });
    const dsExtLabel =
      hasWpilog && hasLegacy
        ? " (.wpilog / .dslog)"
        : hasWpilog
          ? " (.wpilog)"
          : hasLegacy
            ? " (.dslog)"
            : "";
    rows.push({
      key: "ds_log",
      name: "Driver Station",
      kind: `${dsLogs.length} file${dsLogs.length === 1 ? "" : "s"}${dsExtLabel}`,
      sizeBytes: dsLogs.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  const lls = files.filter((f) => f.category === "limelight_video");
  lls.forEach((f, idx) => {
    const label = f.source_device || (idx === 0 ? "Limelight Front" : `Limelight ${idx + 1}`);
    const ext = f.original_filename.split(".").pop() || "avi";
    rows.push({
      key: `ll-${f.relative_path}`,
      name: label,
      kind: `Match clip (.${ext})`,
      sizeBytes: f.size_bytes,
    });
  });

  const fvs = files.filter((f) => f.category === "field_video");
  if (fvs.length > 0) {
    const rawName = fvs[0].original_filename;
    const ext = rawName.includes(".")
      ? rawName.split(".").pop()?.toLowerCase() || "mp4"
      : "mp4";
    rows.push({
      key: "field_video",
      name: "Field video",
      kind: fvs.length === 1 ? `Field clip (.${ext})` : `${fvs.length} field clips`,
      sizeBytes: fvs.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  if (rows.length === 0) {
    return files.map((f) => ({
      key: f.relative_path,
      name: f.original_filename,
      kind: f.category,
      sizeBytes: f.size_bytes,
    }));
  }

  return rows;
}

export function ArchiveView({
  bundles,
  selectedBundleId,
  onSelectBundle,
  onOpenBundleDetail,
  onRefresh,
  freeGb,
  pendingPitCount,
  refreshing = false,
}: ArchiveViewProps) {
  const [filterMode, setFilterMode] = useState<"all" | "matches" | "test">("all");
  const listScrollRef = useRef<HTMLDivElement>(null);
  const listContentRef = useRef<HTMLDivElement>(null);
  const detailScrollRef = useRef<HTMLDivElement>(null);
  const detailContentRef = useRef<HTMLDivElement>(null);
  const testCount = bundles.filter((b) => b.bundle_kind === "test").length;

  const filteredBundles = bundles.filter((b) => {
    if (filterMode === "matches") return b.bundle_kind !== "test" && b.event_code !== "UNMATCHED";
    if (filterMode === "test") return b.bundle_kind === "test";
    return true;
  });

  const selected =
    filteredBundles.find((b) => b.bundle_id === selectedBundleId) ?? filteredBundles[0] ?? null;

  const manifestRows = selected ? formatManifestRows(selected.files) : [];
  const unconvertedAvi = selected
    ? needsLimelightConversion(selected.files) ||
      selected.files.some(
        (f) =>
          f.category === "field_video" &&
          !f.source_device.endsWith(":ffmpeg") &&
          [".mov", ".m4v", ".mkv", ".avi", ".webm"].some((ext) =>
            f.original_filename.toLowerCase().endsWith(ext)
          )
      )
    : false;
  const shuttleSynced = selected?.sync_state.shuttle_ssd === "complete";
  const pitSynced = selected?.sync_state.pit_pc === "complete";
  const selectedUnmatched = selected?.event_code === "UNMATCHED";

  const listHasOverflow = useHasOverflow(listScrollRef, listContentRef, [
    filteredBundles.length,
    filterMode,
  ]);
  useRubberBand(listScrollRef, listContentRef, listHasOverflow);

  const detailHasOverflow = useHasOverflow(detailScrollRef, detailContentRef, [
    selected?.bundle_id,
    manifestRows.length,
  ]);
  useRubberBand(detailScrollRef, detailContentRef, detailHasOverflow);

  return (
    <div className="flex h-full min-h-0 w-full flex-col gap-4 overflow-hidden p-6">
      {/* Header Row */}
      <div className="flex shrink-0 items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            Match archive
          </h1>
          <p className="text-[15px] text-hig-ink-secondary hig-tabular">
            {bundles.length} matches saved ·{" "}
            {freeGb != null ? `${freeGb} GB free` : "— GB free"} · {pendingPitCount} pending Pit
            sync
          </p>
        </div>

        <div className="flex items-center gap-3">
          <PressableButton
            onClick={onRefresh}
            data-testid="archive-refresh-btn"
            className="flex h-[52px] items-center gap-2.5 rounded-hig-control bg-hig-surface-raised pl-[18px] pr-5 text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            <RefreshCw
              className={`h-[18px] w-[18px] text-hig-ink-secondary ${
                refreshing ? "animate-spin" : ""
              }`}
            />
            <span>Refresh list</span>
          </PressableButton>
        </div>
      </div>

      {/* Filter Pills */}
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {(
          [
            ["all", `All (${bundles.length})`],
            ["matches", "Matches"],
            ["test", `Test Runs (${testCount})`],
          ] as const
        ).map(([key, label]) => (
          <PressableButton
            key={key}
            onClick={() => setFilterMode(key)}
            className={`h-12 min-h-[48px] rounded-full border px-4 text-[14px] font-semibold ${
              filterMode === key
                ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
            }`}
          >
            {label}
          </PressableButton>
        ))}
      </div>

      {/* Master-Detail Split (viewport-locked: each pane scrolls independently only on overflow) */}
      <div className="flex min-h-0 flex-1 items-stretch gap-6 overflow-hidden">
        {/* Left: Match List Card */}
        <section
          aria-label="Recorded matches"
          className="flex min-h-0 w-[61.4%] min-w-[520px] flex-col overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
        >
          <div
            ref={listScrollRef}
            role="listbox"
            aria-label="Match archive list"
            className={`min-h-0 flex-1 ${
              listHasOverflow ? "hig-scroll-clean pr-1" : "hig-scroll-locked"
            }`}
          >
            <div ref={listContentRef} className="flex flex-col gap-1.5">
            {filteredBundles.length === 0 ? (
              <div className="flex flex-1 items-center justify-center rounded-hig-tile bg-hig-inset p-8 text-[15px] text-hig-ink-tertiary">
                No match bundles in this filter.
              </div>
            ) : (
              filteredBundles.map((b, idx) => {
                const isSel = selected?.bundle_id === b.bundle_id;
                const isPitSynced = b.sync_state.pit_pc === "complete";
                const isAllSynced =
                  isPitSynced && b.sync_state.shuttle_ssd === "complete";
                const isPitPending = !isPitSynced;
                const isUnmatched = b.event_code === "UNMATCHED";
                const isNeedsReview =
                  b.drive_approval === "pending_review" ||
                  b.files.some((f) => f.sort_confidence === "needs_review");
                const isTestRun = b.bundle_kind === "test";

                return (
                  <PressableButton
                    key={b.bundle_id}
                    role="option"
                    aria-selected={isSel}
                    data-testid={`match-row-${b.display_name.toLowerCase()}`}
                    pressedScale={0.985}
                    onClick={() => onSelectBundle(b)}
                    className={`flex h-[88px] w-full shrink-0 items-center justify-between rounded-hig-tile pr-5 text-left ${
                      isSel
                        ? "border border-hig-sep-strong bg-hig-surface-raised pl-3"
                        : `pl-7 hig-hover-row ${
                            idx < filteredBundles.length - 1
                              ? "border-b border-hig-sep-hairline rounded-b-none"
                              : ""
                          }`
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      {isSel && (
                        <span
                          aria-hidden="true"
                          className="h-11 w-1 shrink-0 rounded-full bg-hig-brand"
                        />
                      )}

                      <span
                        className={`flex h-[46px] min-w-[76px] max-w-[140px] shrink-0 items-center justify-center overflow-hidden rounded-hig-badge border font-mono text-[17px] font-bold hig-tabular ${
                          isUnmatched
                            ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                            : isSel
                              ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                              : isPitPending
                                ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                                : "border-hig-sep-hairline bg-hig-inset text-hig-ink-primary"
                        }`}
                      >
                        <span className="truncate px-2 leading-none">
                          {formatMatchDisplayLabel(b.display_name, b.season_year, b.match_type, b.match_number)}
                        </span>
                      </span>

                      <div className="ml-1 flex min-w-0 flex-col gap-1">
                        <span
                          className={`truncate text-[16px] text-hig-ink-primary ${
                            isSel ? "font-semibold" : "font-medium"
                          }`}
                        >
                          {summarizeBundle(b)}
                        </span>
                        <span className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                          {isUnmatched
                            ? `No FMS · Updated ${formatTime(b.updated_at)}`
                            : `Updated ${formatTime(b.updated_at)}`}
                        </span>
                      </div>
                    </div>

                    <div className="ml-3 flex shrink-0 items-center gap-3">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[13px] font-semibold ${
                          isNeedsReview
                            ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                            : isTestRun
                              ? "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
                              : isAllSynced || isPitSynced
                                ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                                : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                        }`}
                      >
                        {isNeedsReview ? (
                          <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                        ) : isTestRun ? null : isAllSynced || isPitSynced ? (
                          <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                        ) : (
                          <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                        )}
                        <span>
                          {isNeedsReview
                            ? "Needs Review"
                            : isTestRun
                              ? "Test Run"
                              : isAllSynced
                                ? "All synced"
                                : isPitSynced
                                  ? "Pit synced"
                                  : "Pit pending"}
                        </span>
                      </span>

                      <ChevronRight
                        className={`h-[18px] w-[18px] ${
                          isSel ? "text-hig-brand" : "text-hig-ink-tertiary"
                        }`}
                      />
                    </div>
                  </PressableButton>
                );
              })
            )}
            </div>
          </div>

          <div className="flex shrink-0 items-center justify-between border-t border-hig-sep-hairline px-4 pt-3 pb-1 text-[13px] font-medium">
            <span className="text-hig-ink-tertiary hig-tabular">
              Showing {filteredBundles.length} of {bundles.length} bundles
            </span>
            <span className="text-hig-ink-secondary">Tap a match to inspect files</span>
          </div>
        </section>

        {/* Right: Selected Match Manifest Card */}
        <section
          aria-label="Selected match manifest"
          className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
        >
          {selected ? (
            <>
              <div className="flex min-h-0 flex-1 flex-col gap-4">
                {/* Header */}
                <div className="flex items-start justify-between gap-3">
                  <div className="flex flex-col gap-1">
                    <span className="hig-eyebrow">
                      Selected match
                    </span>
                    <h2 className="text-[26px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary hig-tabular">
                      {formatMatchDisplayLabel(selected.display_name, selected.season_year, selected.match_type, selected.match_number)} · {selectedUnmatched ? "No FMS log" : selected.event_code}
                    </h2>
                    {selectedUnmatched && (
                      <p className="text-[13px] text-hig-ink-tertiary">
                        Not matched to a session — open the files to assign a match.
                      </p>
                    )}
                  </div>
                  <span className="shrink-0 rounded-hig-sm border border-hig-sep-hairline bg-hig-inset px-2.5 py-1.5 font-mono text-[13px] font-semibold text-hig-ink-secondary hig-tabular">
                    {formatTime(selected.updated_at)}
                  </span>
                </div>

                {/* Sync Capsules (44px tall) */}
                <div className="grid grid-cols-2 gap-3">
                  {[
                    { key: "USB shuttle", ok: shuttleSynced },
                    { key: "Pit PC", ok: pitSynced },
                  ].map((item) => (
                    <div
                      key={item.key}
                      className={`flex h-11 items-center justify-between rounded-hig-control border px-3.5 ${
                        item.ok
                          ? "border-hig-ok-border bg-hig-ok-surface"
                          : "border-hig-warn-border bg-hig-warn-surface"
                      }`}
                    >
                      <span className="text-[13px] font-medium text-hig-ink-secondary">
                        {item.key}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1.5 text-[13px] font-bold ${
                          item.ok ? "text-hig-ok-text" : "text-hig-warn-text"
                        }`}
                      >
                        {item.ok ? (
                          <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                        ) : (
                          <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                        )}
                        <span>{item.ok ? "Synced" : "Pending"}</span>
                      </span>
                    </div>
                  ))}
                </div>

                {/* Files Manifest List */}
                <div
                  ref={detailScrollRef}
                  className={`min-h-0 flex-1 ${
                    detailHasOverflow ? "hig-scroll-clean pr-1" : "hig-scroll-locked"
                  }`}
                >
                  <div ref={detailContentRef} className="flex flex-col">
                  {manifestRows.map((row, idx) => (
                    <div
                      key={row.key}
                      className={`flex h-[60px] shrink-0 items-center justify-between gap-3 ${
                        idx < manifestRows.length - 1
                          ? "border-b border-hig-sep-hairline"
                          : ""
                      }`}
                    >
                      <div className="flex min-w-0 flex-col gap-0.5">
                        <span className="truncate text-[16px] font-semibold text-hig-ink-primary">
                          {row.name}
                        </span>
                        <span className="truncate font-mono text-[13px] text-hig-ink-tertiary">
                          {row.kind}
                        </span>
                      </div>
                      <span className="shrink-0 font-mono text-[15px] font-semibold text-hig-ink-secondary hig-tabular">
                        {formatBytes(row.sizeBytes)}
                      </span>
                    </div>
                  ))}
                  </div>
                </div>
              </div>

              <PressableButton
                onClick={() => onOpenBundleDetail(selected)}
                data-testid="open-match-files-btn"
                className="mt-4 flex h-[54px] w-full shrink-0 items-center justify-center gap-2.5 rounded-hig-control hig-btn-primary text-[16px]"
              >
                <FolderOpen className="h-5 w-5" />
                <span>Open {formatMatchDisplayLabel(selected.display_name, selected.season_year, selected.match_type, selected.match_number)} files</span>
              </PressableButton>

              {unconvertedAvi && (
                <p className="mt-2 shrink-0 text-center text-[13px] text-hig-ink-tertiary">
                  Contains unconverted video clips — open the files to convert them to .mp4.
                </p>
              )}
            </>
          ) : (
            <div className="flex flex-1 items-center justify-center text-[15px] text-hig-ink-tertiary">
              Select a match to inspect its files.
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
