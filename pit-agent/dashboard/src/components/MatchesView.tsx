import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  ExternalLink,
  FolderOpen,
  RefreshCw,
} from "lucide-react";
import { PressableButton } from "../motion/spring";
import {
  formatBytes,
  formatTime,
  type BundleFileEntry,
  type MatchManifest,
} from "../types";

interface MatchesViewProps {
  matches: MatchManifest[];
  events: string[];
  eventFilter: string;
  onEventFilterChange: (ev: string) => void;
  selectedBundleId: string | null;
  onSelectBundle: (bundle: MatchManifest) => void;
  onSyncCartNow: () => void;
  onOpenAdvantageScope: (bundleId: string) => void;
  onOpenFolder: (bundleId: string) => void;
  archiveRoot: string;
  totalMatchesCount: number;
  syncingCart?: boolean;
}

function summarizePitBundle(m: MatchManifest): string {
  const logs = m.files.filter((f) => f.category === "robot_log").length;
  const hoots = m.files.filter((f) => f.category === "hoot_log").length;
  const ds = m.files.filter((f) => f.category === "ds_log").length;
  const ll = m.files.filter((f) => f.category === "limelight_video");
  const fv = m.files.filter((f) => f.category === "field_video");
  const fvBytes = fv.reduce((s, f) => s + f.size_bytes, 0);

  const parts: string[] = [];
  if (logs > 0) parts.push(logs > 1 ? `${logs} WPILib` : "WPILib");
  if (hoots > 0) parts.push(hoots > 1 ? `${hoots} Hoot` : "Hoot");
  if (ds > 0) parts.push(`${ds} DS`);
  if (ll.length > 0) {
    const hasMp4 = ll.some((f) => f.original_filename.toLowerCase().endsWith(".mp4"));
    parts.push(`${ll.length} LL${hasMp4 ? " (MP4)" : ""}`);
  }
  if (fv.length > 0) {
    parts.push(
      parts.length === 0
        ? `Field video only · ${formatBytes(fvBytes)}`
        : `${formatBytes(fvBytes)} video`
    );
  }
  return parts.length > 0 ? parts.join(" · ") : `${m.files.length} files synced`;
}

function buildManifestRows(files: BundleFileEntry[]) {
  const rows: { key: string; name: string; kind: string; sizeBytes: number }[] = [];

  const wpilogs = files.filter((f) => f.category === "robot_log");
  if (wpilogs.length > 0) {
    rows.push({
      key: "wpilog",
      name: "Robot telemetry",
      kind: wpilogs.length > 1 ? `${wpilogs.length} files (.wpilog)` : ".wpilog",
      sizeBytes: wpilogs.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  const hoots = files.filter((f) => f.category === "hoot_log");
  if (hoots.length > 0) {
    rows.push({
      key: "hoot",
      name: "CANivore log",
      kind: hoots.length > 1 ? `${hoots.length} files (.hoot)` : "CTRE .hoot",
      sizeBytes: hoots.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  const dsLogs = files.filter((f) => f.category === "ds_log");
  if (dsLogs.length > 0) {
    rows.push({
      key: "ds",
      name: "Driver Station",
      kind: `${dsLogs.length} file${dsLogs.length === 1 ? "" : "s"} (.dslog)`,
      sizeBytes: dsLogs.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  const lls = files.filter((f) => f.category === "limelight_video");
  lls.forEach((f, idx) => {
    const isMp4 = f.original_filename.toLowerCase().endsWith(".mp4");
    rows.push({
      key: `ll-${f.relative_path}`,
      name: f.source_device || (idx === 0 ? "Limelight Front" : `Limelight ${idx + 1}`),
      kind: isMp4 ? "H.264 transcoded (.mp4)" : "Raw MJPEG clip (.avi)",
      sizeBytes: f.size_bytes,
    });
  });

  const fvs = files.filter((f) => f.category === "field_video");
  if (fvs.length > 0) {
    rows.push({
      key: "fv",
      name: "Field video",
      kind: "Android capture (.mp4)",
      sizeBytes: fvs.reduce((s, f) => s + f.size_bytes, 0),
    });
  }

  if (rows.length === 0) {
    return files.slice(0, 6).map((f) => ({
      key: f.relative_path,
      name: f.original_filename,
      kind: f.category,
      sizeBytes: f.size_bytes,
    }));
  }
  return rows.slice(0, 6);
}

export function MatchesView({
  matches,
  events,
  eventFilter,
  onEventFilterChange,
  selectedBundleId,
  onSelectBundle,
  onSyncCartNow,
  onOpenAdvantageScope,
  onOpenFolder,
  archiveRoot,
  totalMatchesCount,
  syncingCart = false,
}: MatchesViewProps) {
  const selected =
    matches.find((m) => m.bundle_id === selectedBundleId) ?? matches[0] ?? null;

  const uploadedCount = matches.filter(
    (m) => m.sync_state.google_drive === "complete"
  ).length;
  const queuedCount = matches.length - uploadedCount;
  const displayTotal = Math.max(totalMatchesCount, matches.length);
  const displayUploaded =
    displayTotal > matches.length
      ? displayTotal - queuedCount
      : uploadedCount;

  const manifestRows = selected ? buildManifestRows(selected.files) : [];
  const canOpenAScope = Boolean(
    selected?.files.some(
      (f) => f.category === "robot_log" || f.category === "hoot_log"
    )
  );
  const driveUploaded = selected?.sync_state.google_drive === "complete";

  return (
    <div className="flex min-h-full w-full flex-col gap-5 p-6">
      {/* Header Row */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            Synced match bundles
          </h1>
          <p className="text-[15px] text-hig-ink-secondary hig-tabular">
            {displayTotal} matches saved · {archiveRoot || "C:\\FRC_MatchData"} ·{" "}
            {displayUploaded} uploaded · {queuedCount} queued for Drive
          </p>
        </div>

        <div className="flex items-center gap-3">
          <div className="relative flex h-[52px] items-center">
            <select
              value={eventFilter}
              onChange={(e) => onEventFilterChange(e.target.value)}
              aria-label="Filter matches by event"
              data-testid="pit-event-filter"
              className="hig-select h-full min-w-[196px] appearance-none rounded-hig-control bg-hig-surface-raised pl-[18px] pr-11 font-mono text-[14px] font-bold text-hig-ink-primary hig-tabular"
            >
              <option value="ALL">All Events</option>
              {events.map((ev) => (
                <option key={ev} value={ev}>
                  {ev}
                </option>
              ))}
            </select>
            <ChevronDown className="hig-select-chevron pointer-events-none absolute right-4 h-[18px] w-[18px] text-hig-ink-secondary" strokeWidth={2.4} />
          </div>

          <PressableButton
            onClick={onSyncCartNow}
            data-testid="pit-sync-cart-now"
            className="flex h-[52px] items-center gap-2.5 rounded-hig-control hig-btn-secondary pl-[18px] pr-[22px] text-[15px]"
          >
            <RefreshCw
              className={`h-[18px] w-[18px] ${syncingCart ? "animate-spin" : ""}`}
            />
            <span>Sync Cart now</span>
          </PressableButton>
        </div>
      </div>

      {/* Master-Detail Split (880px list / flex-1 inspector) */}
      <div className="flex min-h-0 flex-1 gap-6">
        {/* Left: Match List Card */}
        <section
          aria-label="Synced match list"
          className="flex min-h-[480px] w-[63.2%] min-w-[560px] flex-col justify-between overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3"
        >
          <div
            role="listbox"
            aria-label="Pit synced matches"
            className="flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto"
          >
            {matches.length === 0 ? (
              <div className="flex flex-1 items-center justify-center rounded-hig-tile bg-hig-inset p-8 text-center text-[15px] text-hig-ink-tertiary">
                No matches synced yet. Plug the Cart Hub into Pit Ethernet or insert FRC_SHUTTLE.
              </div>
            ) : (
              matches.map((m, idx) => {
                const isSel = selected?.bundle_id === m.bundle_id;
                const isUploaded = m.sync_state.google_drive === "complete";
                const isUnmatched = m.event_code === "UNMATCHED";
                return (
                  <PressableButton
                    key={m.bundle_id}
                    role="option"
                    aria-selected={isSel}
                    data-testid={`pit-match-${m.display_name.toLowerCase()}`}
                    pressedScale={0.985}
                    onClick={() => onSelectBundle(m)}
                    className={`flex h-[92px] w-full shrink-0 items-center justify-between rounded-hig-tile pr-5 text-left ${
                      isSel
                        ? "border border-hig-sep-strong bg-hig-surface-raised pl-3"
                        : `pl-7 hig-hover-row ${
                            idx < matches.length - 1
                              ? "border-b border-hig-sep-hairline rounded-b-none"
                              : ""
                          }`
                    }`}
                  >
                    <div className="flex min-w-0 items-center gap-3">
                      {isSel && (
                        <span
                          aria-hidden="true"
                          className="h-[46px] w-1 shrink-0 rounded-full bg-hig-brand"
                        />
                      )}

                      <span
                        className={`flex h-[46px] min-w-[76px] max-w-[140px] shrink-0 items-center justify-center overflow-hidden rounded-hig-badge border font-mono text-[17px] font-bold hig-tabular ${
                          isSel && !isUnmatched
                            ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                            : !isUploaded || isUnmatched
                              ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                              : "border-hig-sep-hairline bg-hig-inset text-hig-ink-primary"
                        }`}
                      >
                        <span className="truncate px-2 leading-none">{m.display_name}</span>
                      </span>

                      <div className="ml-1 flex min-w-0 flex-col gap-1">
                        <span
                          className={`truncate text-[16px] text-hig-ink-primary ${
                            isSel ? "font-semibold" : "font-medium"
                          }`}
                        >
                          {summarizePitBundle(m)}
                        </span>
                        <span className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                          {isUnmatched
                            ? `No FMS · ${m.event_dir} · Updated ${formatTime(m.updated_at)}`
                            : `${m.event_dir} · Updated ${formatTime(m.updated_at)}`}
                        </span>
                      </div>
                    </div>

                    <div className="ml-3 flex shrink-0 items-center gap-3">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[13px] font-semibold ${
                          isUploaded
                            ? "border-hig-ok-border bg-hig-ok-surface text-hig-ok-text"
                            : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                        }`}
                      >
                        {isUploaded ? (
                          <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                        ) : (
                          <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                        )}
                        <span>{isUploaded ? "Drive uploaded" : "Drive queued"}</span>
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

          <div className="flex shrink-0 items-center justify-between border-t border-hig-sep-hairline px-4 pt-3 pb-1 text-[13px] font-medium">
            <span className="text-hig-ink-tertiary hig-tabular">
              Showing {Math.min(matches.length, 6)} latest of {displayTotal} synced matches
            </span>
            <span className="text-hig-ink-secondary">
              Select a match to launch AdvantageScope or open files
            </span>
          </div>
        </section>

        {/* Right: Selected Match Pit Inspector */}
        <section
          aria-label="Selected match pit inspector"
          className="flex min-h-[480px] min-w-0 flex-1 flex-col justify-between overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
        >
          {selected ? (
            <>
              <div className="flex min-h-0 flex-1 flex-col gap-4">
                <div className="flex shrink-0 items-start justify-between gap-3">
                  <div className="flex flex-col gap-1">
                    <span className="hig-eyebrow">
                      Selected match
                    </span>
                    <h2 className="text-[26px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary hig-tabular">
                      {selected.display_name} ·{" "}
                      {selected.event_code === "UNMATCHED"
                        ? "No FMS log"
                        : selected.event_dir}
                    </h2>
                  </div>
                  <span className="shrink-0 rounded-hig-sm border border-hig-sep-hairline bg-hig-inset px-2.5 py-1.5 font-mono text-[13px] font-semibold text-hig-ink-secondary hig-tabular">
                    {formatTime(selected.updated_at)}
                  </span>
                </div>

                {/* Sync Capsules */}
                <div className="grid shrink-0 grid-cols-2 gap-3">
                  <div className="flex h-11 items-center justify-between rounded-hig-control border border-hig-ok-border bg-hig-ok-surface px-3.5">
                    <span className="text-[13px] font-medium text-hig-ink-secondary">
                      Local NVMe
                    </span>
                    <span className="inline-flex items-center gap-1.5 text-[13px] font-bold text-hig-ok-text">
                      <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                      <span>Verified</span>
                    </span>
                  </div>

                  <div
                    className={`flex h-11 items-center justify-between rounded-hig-control border px-3.5 ${
                      driveUploaded
                        ? "border-hig-ok-border bg-hig-ok-surface"
                        : "border-hig-warn-border bg-hig-warn-surface"
                    }`}
                  >
                    <span className="text-[13px] font-medium text-hig-ink-secondary">
                      Google Drive
                    </span>
                    <span
                      className={`inline-flex items-center gap-1.5 text-[13px] font-bold ${
                        driveUploaded ? "text-hig-ok-text" : "text-hig-warn-text"
                      }`}
                    >
                      {driveUploaded ? (
                        <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                      ) : (
                        <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                      )}
                      <span>{driveUploaded ? "Uploaded" : "Queued"}</span>
                    </span>
                  </div>
                </div>

                {/* File Manifest Rows */}
                <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
                  {manifestRows.map((row, idx) => (
                    <div
                      key={row.key}
                      className={`flex min-h-[54px] flex-1 items-center justify-between gap-3 py-1.5 ${
                        idx < manifestRows.length - 1
                          ? "border-b border-hig-sep-hairline"
                          : ""
                      }`}
                    >
                      <div className="flex min-w-0 flex-col gap-0.5">
                        <span className="truncate text-[15px] font-semibold text-hig-ink-primary">
                          {row.name}
                        </span>
                        <span className="truncate font-mono text-[12px] text-hig-ink-tertiary">
                          {row.kind}
                        </span>
                      </div>
                      <span className="shrink-0 font-mono text-[14px] font-semibold text-hig-ink-secondary hig-tabular">
                        {formatBytes(row.sizeBytes)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>

              <div className="mt-4 flex shrink-0 flex-col gap-2.5">
                <PressableButton
                  disabled={!canOpenAScope}
                  onClick={() => onOpenAdvantageScope(selected.bundle_id)}
                  data-testid="pit-open-advantagescope"
                  className="flex h-[54px] w-full items-center justify-center gap-2.5 rounded-hig-control hig-btn-primary text-[16px]"
                >
                  <ExternalLink className="h-5 w-5" />
                  <span>Open {selected.display_name} in AdvantageScope</span>
                </PressableButton>

                <PressableButton
                  onClick={() => onOpenFolder(selected.bundle_id)}
                  data-testid="pit-open-folder"
                  className="flex h-[52px] w-full items-center justify-center gap-2.5 rounded-hig-control bg-hig-surface-raised text-[15px] font-semibold text-hig-ink-primary hig-hover-surface"
                >
                  <FolderOpen className="h-5 w-5 text-hig-ink-secondary" />
                  <span>Open local folder</span>
                </PressableButton>
              </div>
            </>
          ) : (
            <div className="flex flex-1 items-center justify-center text-[15px] text-hig-ink-tertiary">
              Select a match bundle to inspect files.
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
