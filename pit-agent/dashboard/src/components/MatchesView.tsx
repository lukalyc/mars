import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpDown,
  Check,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CloudUpload,
  ExternalLink,
  FolderOpen,
  RefreshCw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import { useHasOverflow, useRubberBand } from "../hooks/useSmartScroll";
import { PressableButton } from "../motion/spring";
import {
  formatBytes,
  formatMatchDisplayLabel,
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
  onOpenAdvantageScope: (bundleId: string, relativePath?: string) => void;
  onOpenDoglogStudio?: (bundleId: string, relativePath?: string) => void;
  onOpenFolder: (bundleId: string) => void;
  onApproveDrive?: (bundleId: string) => void;
  onApproveAllReview?: (bundleIds: string[]) => Promise<void> | void;
  approvingAllReview?: boolean;
  onReassignBundle?: (bundle: MatchManifest) => void;
  onMoveFile?: (bundle: MatchManifest, file: BundleFileEntry) => void;
  onMoveFilesBatch?: (bundle: MatchManifest, relativePaths: string[]) => void;
  onDeleteBundle?: (bundleId: string) => void;
  archiveRoot: string;
  totalMatchesCount: number;
  syncingCart?: boolean;
  advantagescopeAvailable?: boolean;
  doglogStudioAvailable?: boolean;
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

export function MatchesView({
  matches,
  events,
  eventFilter,
  onEventFilterChange,
  selectedBundleId,
  onSelectBundle,
  onSyncCartNow,
  onOpenAdvantageScope,
  onOpenDoglogStudio,
  onOpenFolder,
  onApproveDrive,
  onApproveAllReview,
  approvingAllReview = false,
  onReassignBundle,
  onMoveFile,
  onMoveFilesBatch,
  onDeleteBundle,
  archiveRoot,
  totalMatchesCount,
  syncingCart = false,
  advantagescopeAvailable = true,
  doglogStudioAvailable = false,
}: MatchesViewProps) {
  const [filterMode, setFilterMode] = useState<"all" | "matches" | "review" | "test">("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [sortMode, setSortMode] = useState<"match" | "newest">("match");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [selectedFiles, setSelectedFiles] = useState<Set<string>>(new Set());
  const listScrollRef = useRef<HTMLDivElement>(null);
  const listContentRef = useRef<HTMLDivElement>(null);
  const detailScrollRef = useRef<HTMLDivElement>(null);
  const detailContentRef = useRef<HTMLDivElement>(null);
  const rowRefs = useRef<Record<string, HTMLButtonElement | null>>({});

  useEffect(() => {
    setSelectedFiles(new Set());
  }, [selectedBundleId]);

  const isBundleReview = (m: MatchManifest) =>
    m.drive_approval === "pending_review" ||
    m.bundle_kind === "pending" ||
    m.files.some((f) => f.sort_confidence === "needs_review");
  const isBundleLocalOnly = (m: MatchManifest) =>
    m.drive_approval === "local_only" || m.bundle_kind === "test";

  const reviewCount = matches.filter(isBundleReview).length;
  const approvableReviewIds = useMemo(
    () =>
      matches
        .filter((m) => isBundleReview(m) && m.event_code !== "UNMATCHED")
        .map((m) => m.bundle_id),
    [matches]
  );
  const testCount = matches.filter(isBundleLocalOnly).length;

  const filteredMatches = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();
    const filtered = matches.filter((m) => {
      if (filterMode === "matches" && (isBundleLocalOnly(m) || m.event_code === "UNMATCHED")) {
        return false;
      }
      if (filterMode === "review" && !isBundleReview(m)) return false;
      if (filterMode === "test" && !isBundleLocalOnly(m)) return false;
      if (!query) return true;
      if (m.display_name.toLowerCase().includes(query)) return true;
      if (
        formatMatchDisplayLabel(m.display_name, m.season_year, m.match_type, m.match_number)
          .toLowerCase()
          .includes(query)
      ) {
        return true;
      }
      if (m.bundle_id.toLowerCase().includes(query)) return true;
      if (m.event_code.toLowerCase().includes(query)) return true;
      if (m.event_dir.toLowerCase().includes(query)) return true;
      if (m.custom_label && m.custom_label.toLowerCase().includes(query)) return true;
      return m.files.some(
        (f) =>
          f.original_filename.toLowerCase().includes(query) ||
          f.relative_path.toLowerCase().includes(query)
      );
    });

    if (sortMode === "newest") {
      return [...filtered].sort((a, b) => {
        const ta = Date.parse(a.updated_at) || 0;
        const tb = Date.parse(b.updated_at) || 0;
        return tb - ta;
      });
    }
    const matchTypeRank: Record<string, number> = { P: 0, Q: 1, E: 2, F: 3 };
    return [...filtered].sort((a, b) => {
      if (a.season_year !== b.season_year) return b.season_year - a.season_year;
      if (a.event_dir !== b.event_dir) return a.event_dir.localeCompare(b.event_dir);
      const ra = a.match_type ? (matchTypeRank[a.match_type] ?? 4) : 4;
      const rb = b.match_type ? (matchTypeRank[b.match_type] ?? 4) : 4;
      if (ra !== rb) return ra - rb;
      const na = a.match_number ?? Number.MAX_SAFE_INTEGER;
      const nb = b.match_number ?? Number.MAX_SAFE_INTEGER;
      if (na !== nb) return na - nb;
      const ta = Date.parse(a.updated_at) || 0;
      const tb = Date.parse(b.updated_at) || 0;
      return tb - ta;
    });
  }, [matches, filterMode, searchQuery, sortMode]);

  const selected =
    filteredMatches.find((m) => m.bundle_id === selectedBundleId) ??
    filteredMatches[0] ??
    null;

  const selectedFilesKey = selected
    ? selected.files.map((f) => f.relative_path).join("\0")
    : "";

  useEffect(() => {
    if (!selected) {
      setSelectedFiles(new Set());
      return;
    }
    const valid = new Set(selected.files.map((f) => f.relative_path));
    setSelectedFiles((prev) => {
      let changed = false;
      const next = new Set<string>();
      for (const p of prev) {
        if (valid.has(p)) next.add(p);
        else changed = true;
      }
      return changed ? next : prev;
    });
  }, [selected?.bundle_id, selectedFilesKey]);

  useEffect(() => {
    setConfirmDeleteId(null);
  }, [selected?.bundle_id]);

  const uploadedCount = matches.filter(
    (m) => m.sync_state.google_drive === "complete"
  ).length;
  const queuedCount = matches.filter(
    (m) =>
      m.sync_state.google_drive !== "complete" &&
      !isBundleReview(m) &&
      !isBundleLocalOnly(m)
  ).length;
  const displayTotal = Math.max(totalMatchesCount, matches.length);
  const displayUploaded = uploadedCount;

  const isWpilogFile = (f: BundleFileEntry) =>
    /[^/\\]\.(?:wpilog|wpilogxz)$/i.test(f.relative_path);
  const isPrimaryLogFile = (f: BundleFileEntry) =>
    f.category === "robot_log" || f.category === "hoot_log";
  const isLaunchableDsLogFile = (f: BundleFileEntry) =>
    f.category === "ds_log" && isWpilogFile(f);
  const pickLargestLogFile = (files: BundleFileEntry[]): BundleFileEntry | null =>
    files.length === 0
      ? null
      : files.reduce((best, cur) =>
          cur.size_bytes > best.size_bytes ||
          (cur.size_bytes === best.size_bytes && cur.relative_path > best.relative_path)
            ? cur
            : best
        );

  const hasPrimaryLog = Boolean(selected?.files.some(isPrimaryLogFile));
  const primaryDsWpilog = pickLargestLogFile(
    selected?.files.filter(isLaunchableDsLogFile) ?? []
  );
  const showSplitDsLogBtn = hasPrimaryLog && primaryDsWpilog !== null;

  const canOpenAScope = hasPrimaryLog || primaryDsWpilog !== null;
  const canOpenDoglog = Boolean(
    selected?.files.some(
      (f) =>
        (f.category === "robot_log" || f.category === "ds_log") &&
        isWpilogFile(f)
    )
  );
  const ascopeDisabled = !canOpenAScope || !advantagescopeAvailable;
  const driveUploaded = selected?.sync_state.google_drive === "complete";
  const selectedNeedsReview = selected ? isBundleReview(selected) : false;
  const selectedLocalOnly = selected ? isBundleLocalOnly(selected) : false;
  const primaryAscopeIsRaised =
    Boolean(selected) &&
    (selectedNeedsReview || selectedLocalOnly) &&
    selected?.event_code !== "UNMATCHED";
  const canMultiSelect = (selected?.files.length ?? 0) > 1 && Boolean(onMoveFilesBatch);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "f" && e.key !== "F") return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (!selected) return;
      const target = e.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName;
        if (
          tag === "INPUT" ||
          tag === "TEXTAREA" ||
          tag === "SELECT" ||
          target.isContentEditable
        ) {
          return;
        }
      }
      if (document.querySelector('[role="dialog"], .hig-modal-sheet')) {
        return;
      }
      e.preventDefault();
      onOpenFolder(selected.bundle_id);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selected, onOpenFolder]);

  const listHasOverflow = useHasOverflow(listScrollRef, listContentRef, [
    filteredMatches.length,
    filterMode,
    eventFilter,
    searchQuery,
    sortMode,
  ]);
  useRubberBand(listScrollRef, listContentRef, listHasOverflow);

  const detailHasOverflow = useHasOverflow(detailScrollRef, detailContentRef, [
    selected?.bundle_id,
    selected?.files.length,
  ]);
  useRubberBand(detailScrollRef, detailContentRef, detailHasOverflow);

  const handleListKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (filteredMatches.length === 0) return;
    const currentIndex = selected
      ? filteredMatches.findIndex((m) => m.bundle_id === selected.bundle_id)
      : -1;

    if (e.key === "ArrowDown") {
      e.preventDefault();
      const nextIdx =
        currentIndex < 0 ? 0 : Math.min(filteredMatches.length - 1, currentIndex + 1);
      const nextBundle = filteredMatches[nextIdx];
      onSelectBundle(nextBundle);
      const nextRow = rowRefs.current[nextBundle.bundle_id];
      nextRow?.scrollIntoView({ block: "nearest" });
      nextRow?.focus({ preventScroll: true });
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      const nextIdx = currentIndex <= 0 ? 0 : currentIndex - 1;
      const nextBundle = filteredMatches[nextIdx];
      onSelectBundle(nextBundle);
      const nextRow = rowRefs.current[nextBundle.bundle_id];
      nextRow?.scrollIntoView({ block: "nearest" });
      nextRow?.focus({ preventScroll: true });
    } else if (e.key === "Enter" && selected) {
      e.preventDefault();
      if (!ascopeDisabled) {
        onOpenAdvantageScope(selected.bundle_id);
      } else {
        onOpenFolder(selected.bundle_id);
      }
    }
  };

  return (
    <div className="flex h-full min-h-0 w-full flex-col gap-4 overflow-hidden p-6">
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

      {/* Filter Pills, Search, Sort & Bulk Approve */}
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {(
            [
              ["all", `All (${matches.length})`],
              ["matches", "Matches"],
              ["review", `Needs Review (${reviewCount})`],
              ["test", `Test Runs (${testCount})`],
            ] as const
          ).map(([key, label]) => (
            <PressableButton
              key={key}
              onClick={() => setFilterMode(key)}
              className={`h-10 rounded-full border px-4 text-[13px] font-semibold ${
                filterMode === key
                  ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                  : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
              }`}
            >
              {label}
            </PressableButton>
          ))}

          {approvableReviewIds.length > 0 && onApproveAllReview && (
            <PressableButton
              disabled={approvingAllReview}
              onClick={() => onApproveAllReview(approvableReviewIds)}
              data-testid="pit-approve-all-review"
              className="flex h-10 items-center gap-1.5 rounded-full border border-hig-ok-border bg-hig-ok-surface px-4 text-[13px] font-bold text-hig-ok-text hig-hover-surface disabled:opacity-60"
            >
              <CheckCheck className="h-4 w-4 shrink-0 text-hig-ok" />
              <span>
                {approvingAllReview
                  ? "Approving…"
                  : `Approve all Needs Review (${approvableReviewIds.length})`}
              </span>
            </PressableButton>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex h-10 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 focus-within:border-hig-active">
            <Search className="h-4 w-4 shrink-0 text-hig-ink-tertiary" />
            <input
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search matches, labels, files…"
              aria-label="Search matches"
              data-testid="pit-search-matches"
              className="w-48 bg-transparent text-[13px] text-hig-ink-primary placeholder:text-hig-ink-tertiary outline-none sm:w-56"
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="Clear match search"
                className="flex h-6 w-6 items-center justify-center rounded text-hig-ink-tertiary hover:text-hig-ink-primary"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>

          <PressableButton
            onClick={() => setSortMode((m) => (m === "match" ? "newest" : "match"))}
            data-testid="pit-sort-toggle"
            className="flex h-10 items-center gap-1.5 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            <ArrowUpDown className="h-3.5 w-3.5 text-hig-ink-secondary" />
            <span>{sortMode === "match" ? "Sort: Match order" : "Sort: Newest"}</span>
          </PressableButton>
        </div>
      </div>

      {/* Master-Detail Split (viewport-locked: each pane scrolls independently only on overflow) */}
      <div className="flex min-h-0 flex-1 items-stretch gap-6 overflow-hidden">
        {/* Left: Match List Card */}
        <section
          aria-label="Synced match list"
          className="flex min-h-0 w-[54%] min-w-[380px] flex-col overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-3 xl:w-[63.2%] xl:min-w-[480px]"
        >
          <div
            ref={listScrollRef}
            role="listbox"
            tabIndex={0}
            aria-label="Pit synced matches"
            onKeyDown={handleListKeyDown}
            className={`min-h-0 flex-1 outline-none focus-visible:ring-2 focus-visible:ring-hig-active ${
              listHasOverflow ? "hig-scroll-clean pr-1" : "hig-scroll-locked"
            }`}
          >
            <div ref={listContentRef} className="flex flex-col gap-1.5">
            {filteredMatches.length === 0 ? (
              <div className="flex flex-1 items-center justify-center rounded-hig-tile bg-hig-inset p-8 text-center text-[15px] text-hig-ink-tertiary">
                {searchQuery.trim()
                  ? `No match bundles matching "${searchQuery.trim()}".`
                  : "No match bundles in this filter."}
              </div>
            ) : (
              filteredMatches.map((m, idx) => {
                const isSel = selected?.bundle_id === m.bundle_id;
                const isUploaded = m.sync_state.google_drive === "complete";
                const isUnmatched = m.event_code === "UNMATCHED";
                const mReview = isBundleReview(m);
                const mLocal = isBundleLocalOnly(m);
                const isNeutralLocal = mLocal && !mReview && !isUnmatched;
                return (
                  <PressableButton
                    key={m.bundle_id}
                    ref={(el) => {
                      rowRefs.current[m.bundle_id] = el;
                    }}
                    role="option"
                    aria-selected={isSel}
                    data-testid={`pit-match-${m.display_name.toLowerCase()}`}
                    pressedScale={0.985}
                    onClick={() => onSelectBundle(m)}
                    className={`flex h-[92px] w-full shrink-0 items-center justify-between rounded-hig-tile pr-5 text-left ${
                      isSel
                        ? "border border-hig-sep-strong bg-hig-surface-raised pl-3"
                        : `pl-7 hig-hover-row ${
                            idx < filteredMatches.length - 1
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
                            : isNeutralLocal
                              ? "border-hig-sep-hairline bg-hig-inset text-hig-ink-primary"
                              : !isUploaded || isUnmatched
                                ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                                : "border-hig-sep-hairline bg-hig-inset text-hig-ink-primary"
                        }`}
                      >
                        <span className="truncate px-2 leading-none">
                          {formatMatchDisplayLabel(m.display_name, m.season_year, m.match_type, m.match_number)}
                        </span>
                      </span>

                      <div className="ml-1 flex min-w-0 flex-col gap-1">
                        <span
                          className={`truncate text-[16px] text-hig-ink-primary ${
                            isSel ? "font-semibold" : "font-medium"
                          }`}
                        >
                          {summarizePitBundle(m)}
                        </span>
                        <span className="truncate font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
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
                            : mReview
                              ? "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                              : mLocal
                                ? "border-hig-sep-subtle bg-hig-inset text-hig-ink-secondary"
                                : "border-hig-warn-border bg-hig-warn-surface text-hig-warn-text"
                        }`}
                      >
                        {isUploaded ? (
                          <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                        ) : mLocal ? null : (
                          <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                        )}
                        <span>
                          {isUploaded
                            ? "Drive uploaded"
                            : mReview
                              ? "Needs Review"
                              : mLocal
                                ? "Local only"
                                : "Drive queued"}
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

          <div className="flex shrink-0 items-center justify-between gap-2 border-t border-hig-sep-hairline px-4 pt-3 pb-1 text-[13px] font-medium">
            <span className="truncate text-hig-ink-tertiary hig-tabular">
              Showing {filteredMatches.length} of {displayTotal} synced bundles
            </span>
            <span className="truncate text-hig-ink-secondary">
              Select a match to launch AdvantageScope or open files
            </span>
          </div>
        </section>

        {/* Right: Selected Match Pit Inspector */}
        <section
          aria-label="Selected match pit inspector"
          className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-hig-card border border-hig-sep-hairline hig-glass p-6"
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
                      {formatMatchDisplayLabel(selected.display_name, selected.season_year, selected.match_type, selected.match_number)} ·{" "}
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
                        : selectedLocalOnly && !selectedNeedsReview
                          ? "border-hig-sep-subtle bg-hig-inset"
                          : "border-hig-warn-border bg-hig-warn-surface"
                    }`}
                  >
                    <span className="text-[13px] font-medium text-hig-ink-secondary">
                      Google Drive
                    </span>
                    <span
                      className={`inline-flex items-center gap-1.5 text-[13px] font-bold ${
                        driveUploaded
                          ? "text-hig-ok-text"
                          : selectedLocalOnly && !selectedNeedsReview
                            ? "text-hig-ink-secondary"
                            : "text-hig-warn-text"
                      }`}
                    >
                      {driveUploaded ? (
                        <CircleCheck className="h-[15px] w-[15px] text-hig-ok" />
                      ) : selectedLocalOnly && !selectedNeedsReview ? null : (
                        <AlertTriangle className="h-[15px] w-[15px] text-hig-warn" />
                      )}
                      <span>
                        {driveUploaded
                          ? "Uploaded"
                          : selectedNeedsReview
                            ? "Needs Review"
                            : selectedLocalOnly
                              ? "Local only"
                              : "Queued"}
                      </span>
                    </span>
                  </div>
                </div>

                {/* Full Scrollable File List with Multi-Select & Per-File Move */}
                {canMultiSelect && onMoveFilesBatch && (
                  <div className="flex shrink-0 items-center justify-between gap-2">
                    <PressableButton
                      onClick={() => {
                        const all = selected.files.map((f) => f.relative_path);
                        const allSel = all.every((p) => selectedFiles.has(p));
                        setSelectedFiles(allSel ? new Set() : new Set(all));
                      }}
                      className="h-8 rounded-hig-control border border-hig-sep-hairline bg-hig-inset px-3 text-[12px] font-semibold text-hig-ink-secondary hig-hover-surface"
                    >
                      {selected.files.every((f) => selectedFiles.has(f.relative_path))
                        ? "Clear selection"
                        : `Select all (${selected.files.length})`}
                    </PressableButton>
                    {selectedFiles.size > 0 && (
                      <PressableButton
                        onClick={() =>
                          onMoveFilesBatch(selected, Array.from(selectedFiles))
                        }
                        className="hig-btn-primary h-8 rounded-hig-control px-3 text-[12px]"
                      >
                        Move selected ({selectedFiles.size})
                      </PressableButton>
                    )}
                  </div>
                )}

                <div
                  ref={detailScrollRef}
                  className={`min-h-0 flex-1 ${
                    detailHasOverflow ? "hig-scroll-clean pr-1" : "hig-scroll-locked"
                  }`}
                >
                  <div ref={detailContentRef} className="flex flex-col gap-2">
                  {selected.files.map((f) => {
                    const isFileChecked = selectedFiles.has(f.relative_path);
                    const isLogFile = isPrimaryLogFile(f) || isLaunchableDsLogFile(f);
                    const toggleFileSelection = () => {
                      setSelectedFiles((prev) => {
                        const next = new Set(prev);
                        if (next.has(f.relative_path)) next.delete(f.relative_path);
                        else next.add(f.relative_path);
                        return next;
                      });
                    };
                    return (
                      <div
                        key={f.relative_path}
                        onClick={
                          canMultiSelect
                            ? () => {
                                if (window.getSelection()?.toString()) return;
                                toggleFileSelection();
                              }
                            : undefined
                        }
                        className={`flex items-center justify-between gap-3 rounded-hig-sm border px-3.5 py-2.5 ${
                          canMultiSelect
                            ? `cursor-pointer ${
                                isFileChecked
                                  ? "border-hig-sep-strong bg-hig-surface-raised shadow-none!"
                                  : "border-hig-sep-hairline bg-hig-inset hig-hover-row"
                              }`
                            : "border-hig-sep-hairline bg-hig-inset"
                        }`}
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          {canMultiSelect && (
                            <PressableButton
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleFileSelection();
                              }}
                              aria-label={`Select ${f.original_filename}`}
                              aria-pressed={isFileChecked}
                              className="flex h-9 w-9 min-h-[36px] min-w-[36px] shrink-0 items-center justify-center rounded-hig-control hig-hover-surface"
                            >
                              <span
                                aria-hidden="true"
                                className={`flex h-5 w-5 items-center justify-center rounded border ${
                                  isFileChecked
                                    ? "border-hig-active bg-hig-active text-hig-ink-inverse"
                                    : "border-hig-sep-strong bg-hig-surface-raised"
                                }`}
                              >
                                {isFileChecked && <Check className="h-3.5 w-3.5" strokeWidth={3} />}
                              </span>
                            </PressableButton>
                          )}
                          <div className="min-w-0">
                            <div className="truncate font-mono text-[13px] font-semibold text-hig-ink-primary">
                              {f.original_filename}
                            </div>
                            <div className="truncate text-[12px] text-hig-ink-tertiary">
                              {f.category}
                              {f.captured_at ? ` · Filmed ${formatTime(f.captured_at)}` : ""}
                              {f.sort_confidence ? ` · ${f.sort_confidence.replace("_", " ")}` : ""}
                            </div>
                          </div>
                        </div>
                        <div
                          onClick={(e) => e.stopPropagation()}
                          className="flex shrink-0 items-center gap-2"
                        >
                          <span className="font-mono text-[13px] font-semibold text-hig-ink-secondary hig-tabular">
                            {formatBytes(f.size_bytes)}
                          </span>
                          {isLogFile && (
                            <PressableButton
                              disabled={!advantagescopeAvailable}
                              onClick={(e) => {
                                e.stopPropagation();
                                onOpenAdvantageScope(selected.bundle_id, f.relative_path);
                              }}
                              aria-label={`Open ${f.original_filename} in AdvantageScope`}
                              title={
                                !advantagescopeAvailable
                                  ? "AdvantageScope not found — configure path in Pit Settings"
                                  : "Open in AdvantageScope"
                              }
                              className={`flex h-8 w-8 items-center justify-center rounded-hig-control border ${
                                !advantagescopeAvailable
                                  ? "cursor-not-allowed border-hig-sep-hairline bg-disabled-bg text-disabled-fg"
                                  : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                              }`}
                            >
                              <ExternalLink className="h-3.5 w-3.5" />
                            </PressableButton>
                          )}
                          {doglogStudioAvailable &&
                            onOpenDoglogStudio &&
                            (f.category === "robot_log" || f.category === "ds_log") &&
                            isWpilogFile(f) && (
                              <PressableButton
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onOpenDoglogStudio(selected.bundle_id, f.relative_path);
                                }}
                                aria-label={`Open ${f.original_filename} in DogLog Studio`}
                                title="Open in DogLog Studio"
                                className="flex h-8 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-2 font-mono text-[11px] font-bold text-hig-ink-primary hig-hover-surface"
                              >
                                DL
                              </PressableButton>
                            )}
                          {onMoveFile && (
                            <PressableButton
                              onClick={(e) => {
                                e.stopPropagation();
                                onMoveFile(selected, f);
                              }}
                              className="h-8 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-2.5 text-[12px] font-semibold text-hig-ink-primary hig-hover-surface"
                            >
                              Move
                            </PressableButton>
                          )}
                        </div>
                      </div>
                    );
                  })}
                  </div>
                </div>
              </div>

              <div className="mt-4 flex shrink-0 flex-col gap-2.5">
                {(selectedNeedsReview || selectedLocalOnly) &&
                  selected.event_code !== "UNMATCHED" &&
                  onApproveDrive && (
                    <PressableButton
                      onClick={() => onApproveDrive(selected.bundle_id)}
                      className="flex h-[52px] w-full items-center justify-center gap-2 rounded-hig-control hig-btn-primary text-[15px]"
                    >
                      <CloudUpload className="h-5 w-5" />
                      <span>Approve &amp; Upload to Drive</span>
                    </PressableButton>
                  )}

                <div className="flex h-[52px] w-full shrink-0 items-center gap-2">
                  <PressableButton
                    disabled={ascopeDisabled}
                    onClick={() => onOpenAdvantageScope(selected.bundle_id)}
                    data-testid="pit-open-advantagescope"
                    title={
                      !advantagescopeAvailable
                        ? "AdvantageScope not found — configure path in Pit Settings"
                        : !canOpenAScope
                          ? "No .wpilog, .wpilogxz, or .hoot file in this bundle"
                          : !hasPrimaryLog && primaryDsWpilog
                            ? `Open DS log ${primaryDsWpilog.original_filename} in AdvantageScope`
                            : undefined
                    }
                    className={`flex h-[52px] min-w-0 flex-1 items-center justify-center gap-2.5 rounded-hig-control px-3 text-[15px] ${
                      ascopeDisabled
                        ? "cursor-not-allowed border border-hig-sep-hairline bg-disabled-bg font-semibold text-disabled-fg"
                        : primaryAscopeIsRaised
                          ? "bg-hig-surface-raised font-semibold text-hig-ink-primary hig-hover-surface"
                          : "hig-btn-primary"
                    }`}
                  >
                    <ExternalLink className="h-5 w-5 shrink-0" />
                    <span className="truncate">
                      Open {formatMatchDisplayLabel(selected.display_name, selected.season_year, selected.match_type, selected.match_number)} in AdvantageScope
                    </span>
                  </PressableButton>

                  {showSplitDsLogBtn && primaryDsWpilog && (
                    <PressableButton
                      disabled={!advantagescopeAvailable}
                      onClick={() =>
                        onOpenAdvantageScope(selected.bundle_id, primaryDsWpilog.relative_path)
                      }
                      data-testid="pit-open-ds-log"
                      aria-label={`Open DS log ${primaryDsWpilog.original_filename} in AdvantageScope`}
                      title={
                        !advantagescopeAvailable
                          ? "AdvantageScope not found — configure path in Pit Settings"
                          : `Open ${primaryDsWpilog.original_filename} in AdvantageScope`
                      }
                      className={`flex h-[52px] shrink-0 items-center justify-center gap-1.5 rounded-hig-control px-3.5 text-[14px] font-semibold whitespace-nowrap ${
                        !advantagescopeAvailable
                          ? "cursor-not-allowed border border-hig-sep-hairline bg-disabled-bg text-disabled-fg"
                          : primaryAscopeIsRaised
                            ? "bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                            : "border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                      }`}
                    >
                      <ExternalLink className="h-4 w-4 shrink-0" />
                      <span>DS Log</span>
                    </PressableButton>
                  )}
                </div>
                {!advantagescopeAvailable && (
                  <p className="text-center text-[12px] text-hig-ink-tertiary">
                    AdvantageScope not found — set path in Settings
                  </p>
                )}

                {doglogStudioAvailable && onOpenDoglogStudio && (
                  <PressableButton
                    disabled={!canOpenDoglog}
                    onClick={() => onOpenDoglogStudio(selected.bundle_id)}
                    data-testid="pit-open-doglog"
                    title={
                      !canOpenDoglog
                        ? "No .wpilog or .wpilogxz file in this bundle"
                        : "Open in DogLog Studio"
                    }
                    className={`flex h-11 w-full items-center justify-center gap-2 rounded-hig-control border text-[13px] font-semibold ${
                      !canOpenDoglog
                        ? "cursor-not-allowed border-hig-sep-hairline bg-disabled-bg text-disabled-fg"
                        : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                    }`}
                  >
                    <ExternalLink className="h-4 w-4" />
                    <span>
                      Open {formatMatchDisplayLabel(selected.display_name, selected.season_year, selected.match_type, selected.match_number)} in DogLog Studio
                    </span>
                  </PressableButton>
                )}

                <div className="flex items-center gap-2.5">
                  {onDeleteBundle && confirmDeleteId === selected.bundle_id ? (
                    <div
                      data-testid="pit-confirm-delete-row"
                      className="flex min-w-0 flex-1 items-center gap-2 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-3 py-1.5"
                    >
                      <span className="shrink-0 text-[13px] font-semibold text-hig-err-text">
                        Delete?
                      </span>
                      <PressableButton
                        onClick={() => setConfirmDeleteId(null)}
                        className="flex h-11 min-w-0 flex-1 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-secondary hig-hover-surface"
                      >
                        Cancel
                      </PressableButton>
                      <PressableButton
                        onClick={() => {
                          setConfirmDeleteId(null);
                          onDeleteBundle(selected.bundle_id);
                        }}
                        className="flex h-11 min-w-0 flex-1 items-center justify-center gap-1.5 rounded-hig-control bg-hig-alert px-3 text-[13px] font-bold text-hig-ink-primary"
                      >
                        Confirm
                      </PressableButton>
                    </div>
                  ) : (
                    <>
                      {onReassignBundle && (
                        <PressableButton
                          onClick={() => onReassignBundle(selected)}
                          className="flex h-11 flex-1 items-center justify-center rounded-hig-control bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                        >
                          {selected.event_code === "UNMATCHED"
                            ? "Assign to match"
                            : "Change match"}
                        </PressableButton>
                      )}
                      <PressableButton
                        onClick={() => onOpenFolder(selected.bundle_id)}
                        data-testid="pit-open-folder"
                        title="Open folder (F)"
                        className="flex h-11 flex-1 items-center justify-center gap-2 rounded-hig-control bg-hig-surface-raised px-3 text-[13px] font-semibold text-hig-ink-primary hig-hover-surface"
                      >
                        <FolderOpen className="h-4 w-4 text-hig-ink-secondary" />
                        <span>Folder</span>
                      </PressableButton>
                      {onDeleteBundle && (
                        <PressableButton
                          onClick={() => setConfirmDeleteId(selected.bundle_id)}
                          aria-label="Delete bundle"
                          className="flex h-11 w-11 shrink-0 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-tertiary hig-hover-surface"
                        >
                          <Trash2 className="h-4 w-4" />
                        </PressableButton>
                      )}
                    </>
                  )}
                </div>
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
