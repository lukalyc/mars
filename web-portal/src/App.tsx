import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  Camera,
  ChevronRight,
  Columns2,
  Download,
  FileCode2,
  Film,
  Lock,
  Menu,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { PressableButton } from "./motion/spring";
import type { PortalMatchSummary } from "./types";

type ActiveTab = "telemetry" | "field_video" | "limelight" | "files";

function formatBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let v = bytes;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`;
}

export function App() {
  const [authRequired, setAuthRequired] = useState(false);
  const [authorized, setAuthorized] = useState(true);
  const [accessCode, setAccessCode] = useState("");
  const [authError, setAuthError] = useState<string | null>(null);

  const [events, setEvents] = useState<string[]>([]);
  const [selectedEvent, setSelectedEvent] = useState<string>("");
  const [matches, setMatches] = useState<PortalMatchSummary[]>([]);
  const [selectedMatch, setSelectedMatch] = useState<PortalMatchSummary | null>(null);
  const [selectedLogPath, setSelectedLogPath] = useState<string>("");

  const [search, setSearch] = useState("");
  const [activeTab, setActiveTab] = useState<ActiveTab>("telemetry");
  const [splitView, setSplitView] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [loadingMatches, setLoadingMatches] = useState(false);
  const [ascopeReady, setAscopeReady] = useState<boolean | null>(null);

  const iframeRef = useRef<HTMLIFrameElement>(null);

  const checkAuthAndLoad = async () => {
    try {
      const resp = await fetch("/api/auth");
      if (resp.ok) {
        const data = (await resp.json()) as { authRequired: boolean; authorized: boolean };
        setAuthRequired(data.authRequired);
        setAuthorized(data.authorized);
        if (!data.authorized) return;
      }
    } catch {
      // default open in dev
    }

    try {
      const evResp = await fetch("/api/events");
      if (evResp.status === 401) {
        setAuthRequired(true);
        setAuthorized(false);
        return;
      }
      if (evResp.ok) {
        const data = (await evResp.json()) as { events: string[] };
        setEvents(data.events);
        if (data.events.length > 0 && !selectedEvent) {
          setSelectedEvent(data.events[0]);
        }
      }
    } catch {
      // ignore offline dev
    }
  };

  const loadMatches = async (eventDir: string) => {
    if (!eventDir) return;
    setLoadingMatches(true);
    try {
      const resp = await fetch(`/api/matches?event=${encodeURIComponent(eventDir)}`);
      if (resp.ok) {
        const data = (await resp.json()) as { matches: PortalMatchSummary[] };
        setMatches(data.matches);
        if (data.matches.length > 0) {
          const first = data.matches[0];
          setSelectedMatch(first);
          const firstLog = first.files.find(
            (f) => f.original_filename.toLowerCase().endsWith(".wpilog") || (f.category === "robot_log" && !f.original_filename.toLowerCase().endsWith(".hoot"))
          );
          setSelectedLogPath(
            firstLog ? `${first.event_dir}/${first.match_dir}/${firstLog.relative_path}` : ""
          );
        } else {
          setSelectedMatch(null);
          setSelectedLogPath("");
        }
      }
    } finally {
      setLoadingMatches(false);
    }
  };

  useEffect(() => {
    checkAuthAndLoad();
    fetch("/ascope/index.html", { method: "HEAD" })
      .then((r) => setAscopeReady(r.ok))
      .catch(() => setAscopeReady(false));
  }, []);

  useEffect(() => {
    if (authorized && selectedEvent) {
      loadMatches(selectedEvent);
    }
  }, [authorized, selectedEvent]);

  const handleSelectMatch = (match: PortalMatchSummary) => {
    setSelectedMatch(match);
    setDrawerOpen(false);
    const logs = match.files.filter(
      (f) => f.original_filename.toLowerCase().endsWith(".wpilog") || (f.category === "robot_log" && !f.original_filename.toLowerCase().endsWith(".hoot"))
    );
    const firstLog = logs[0];
    const logRel = firstLog
      ? `${match.event_dir}/${match.match_dir}/${firstLog.relative_path}`
      : "";
    setSelectedLogPath(logRel);
    if (logRel && iframeRef.current?.contentWindow) {
      iframeRef.current.contentWindow.postMessage({ type: "open-log", file: logRel }, window.location.origin);
    }
  };

  const handleSelectLogFile = (logPath: string) => {
    setSelectedLogPath(logPath);
    if (iframeRef.current?.contentWindow) {
      iframeRef.current.contentWindow.postMessage({ type: "open-log", file: logPath }, window.location.origin);
    }
  };

  const submitAccessCode = async (e: React.FormEvent) => {
    e.preventDefault();
    setAuthError(null);
    const resp = await fetch("/api/auth", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: accessCode }),
    });
    if (!resp.ok) {
      setAuthError("Invalid team access code");
      return;
    }
    setAuthorized(true);
    await checkAuthAndLoad();
  };

  const filteredMatches = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return matches;
    return matches.filter(
      (m) =>
        m.display_name.toLowerCase().includes(q) ||
        m.bundle_id.toLowerCase().includes(q) ||
        m.files.some((f) => f.original_filename.toLowerCase().includes(q))
    );
  }, [matches, search]);

  const currentLogs = selectedMatch?.files.filter(
    (f) => f.original_filename.toLowerCase().endsWith(".wpilog") || (f.category === "robot_log" && !f.original_filename.toLowerCase().endsWith(".hoot"))
  ) ?? [];
  const currentFieldVideos = selectedMatch?.files.filter((f) => f.category === "field_video") ?? [];
  const currentLimelights =
    selectedMatch?.files.filter((f) => f.category === "limelight_video") ?? [];

  const encodedMediaUrl = (relPath: string) => {
    if (!selectedMatch) return "";
    return `/api/media/${[selectedMatch.event_dir, selectedMatch.match_dir, ...relPath.split("/")]
      .map(encodeURIComponent)
      .join("/")}`;
  };

  const encodedLogDownloadUrl = (relPath: string) => {
    if (!selectedMatch) return "";
    return `/api/logs/${[selectedMatch.event_dir, selectedMatch.match_dir, ...relPath.split("/")]
      .map(encodeURIComponent)
      .join("/")}`;
  };

  if (authRequired && !authorized) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-hig-canvas p-6">
        <form
          onSubmit={submitAccessCode}
          className="w-full max-w-sm rounded-hig-card border border-hig-sep-subtle bg-hig-surface p-6 shadow-hig-overlay"
        >
          <div className="mb-5 flex items-center gap-3.5">
            <div className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-brand text-hig-ink-inverse shadow-hig-control">
              <Lock className="h-5 w-5" />
            </div>
            <div>
              <div className="font-mono text-[12px] font-bold uppercase tracking-[0.08em] text-hig-ink-tertiary">
                Team 118 Robonauts
              </div>
              <h1 className="text-[20px] font-bold tracking-[-0.02em] text-hig-ink-primary">
                MARS Match Portal
              </h1>
            </div>
          </div>
          <label className="block text-[13px] font-semibold text-hig-ink-secondary">
            Team access code
          </label>
          <input
            type="password"
            value={accessCode}
            onChange={(e) => setAccessCode(e.target.value)}
            placeholder="Enter code"
            className="mt-2 h-12 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 text-[16px] text-hig-ink-primary outline-none focus:border-hig-active"
          />
          {authError && (
            <p className="mt-2 text-[13px] font-semibold text-hig-err-text">{authError}</p>
          )}
          <PressableButton
            type="submit"
            className="mt-5 flex h-12 w-full items-center justify-center rounded-hig-control bg-hig-brand text-[16px] font-bold text-hig-ink-inverse shadow-hig-control"
          >
            Unlock portal
          </PressableButton>
        </form>
      </div>
    );
  }

  return (
    <div className="flex h-screen w-screen flex-col bg-hig-canvas text-hig-ink-primary">
      {/* Top Bar (80px desktop / responsive) */}
      <header className="flex min-h-[76px] shrink-0 flex-wrap items-center justify-between gap-3 border-b border-hig-sep-hairline bg-hig-topbar px-6 py-3">
        <div className="flex items-center gap-4">
          <PressableButton
            onClick={() => setDrawerOpen(true)}
            aria-label="Open match list"
            className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary shadow-hig-control lg:hidden"
          >
            <Menu className="h-5 w-5" />
          </PressableButton>

          <span className="flex h-11 w-[60px] items-center justify-center rounded-hig-control bg-hig-brand text-[18px] font-extrabold tracking-[-0.02em] text-hig-ink-inverse shadow-hig-control hig-tabular">
            118
          </span>

          <div>
            <h1 className="text-[18px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              MARS Match Portal
            </h1>
            {selectedMatch && (
              <p className="font-mono text-[13px] text-hig-ink-secondary hig-tabular">
                <span className="font-semibold text-hig-active-text">
                  {selectedMatch.event_dir}
                </span>{" "}
                · <span className="font-bold text-hig-ink-primary">{selectedMatch.display_name}</span>
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <select
            value={selectedEvent}
            onChange={(e) => setSelectedEvent(e.target.value)}
            aria-label="Select FRC event"
            className="h-11 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 font-mono text-[14px] font-bold text-hig-ink-primary outline-none focus:border-hig-active"
          >
            {events.length === 0 && <option value="">No Events Found</option>}
            {events.map((ev) => (
              <option key={ev} value={ev}>
                {ev.replace(/_/g, " ")}
              </option>
            ))}
          </select>

          <PressableButton
            onClick={() => selectedEvent && loadMatches(selectedEvent)}
            aria-label="Refresh matches"
            title="Refresh matches"
            className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary shadow-hig-control hig-hover-surface"
          >
            <RefreshCw className={`h-4 w-4 ${loadingMatches ? "animate-spin" : ""}`} />
          </PressableButton>

          <PressableButton
            onClick={() => setSplitView((v) => !v)}
            aria-pressed={splitView}
            className={`hidden h-11 items-center gap-2 rounded-hig-control border px-4 text-[14px] font-semibold shadow-hig-control lg:inline-flex ${
              splitView
                ? "border-hig-active-border bg-hig-active-surface text-hig-active-text"
                : "border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-secondary hig-hover-surface"
            }`}
          >
            <Columns2 className="h-4 w-4" />
            <span>Split view</span>
          </PressableButton>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        {/* Match Sidebar (Desktop permanent, Mobile spring drawer) */}
        <aside
          className={`${
            drawerOpen
              ? "fixed inset-0 z-50 flex bg-hig-scrim backdrop-blur-sm lg:static lg:bg-transparent lg:backdrop-blur-none"
              : "hidden lg:flex"
          } w-full shrink-0 lg:w-[340px]`}
        >
          <div className="hig-drawer-panel flex h-full w-[340px] flex-col border-r border-hig-sep-hairline bg-hig-surface p-4">
            <div className="mb-3 flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute top-3.5 left-3.5 h-4 w-4 text-hig-ink-tertiary" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Filter matches (Q42, E11…)"
                  className="h-11 w-full rounded-hig-control border border-hig-sep-subtle bg-hig-inset pr-3 pl-10 text-[14px] text-hig-ink-primary outline-none focus:border-hig-active"
                />
              </div>
              <PressableButton
                onClick={() => setDrawerOpen(false)}
                aria-label="Close match drawer"
                className="flex h-11 w-11 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary lg:hidden"
              >
                <X className="h-4 w-4" />
              </PressableButton>
            </div>

            <div className="flex-1 space-y-2 overflow-y-auto pr-1">
              {filteredMatches.map((m) => {
                const isSelected = selectedMatch?.bundle_id === m.bundle_id;
                const logCount = m.files.filter((f) => f.category === "robot_log").length;
                const hootCount = m.files.filter((f) => f.category === "hoot_log").length;
                const dsCount = m.files.filter((f) => f.category === "ds_log").length;
                const videoCount = m.files.filter((f) => f.category === "field_video").length;
                const llCount = m.files.filter((f) => f.category === "limelight_video").length;
                return (
                  <PressableButton
                    key={m.bundle_id}
                    pressedScale={0.985}
                    onClick={() => handleSelectMatch(m)}
                    className={`flex w-full items-center gap-3 rounded-hig-tile border p-3.5 text-left ${
                      isSelected
                        ? "border-hig-sep-strong bg-hig-surface-raised shadow-hig-control"
                        : "border-hig-sep-hairline bg-hig-inset/70 hig-hover-row"
                    }`}
                  >
                    {isSelected && (
                      <span
                        aria-hidden="true"
                        className="h-10 w-1 shrink-0 rounded-full bg-hig-brand"
                      />
                    )}
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-[16px] font-extrabold text-hig-ink-primary hig-tabular">
                          {m.display_name}
                        </span>
                        <span className="font-mono text-[12px] font-semibold text-hig-ink-tertiary hig-tabular">
                          {m.event_code}
                        </span>
                      </div>
                      <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px] font-semibold hig-tabular">
                        {logCount > 0 && (
                          <span className="rounded-full border border-hig-ok-border bg-hig-ok-surface px-2 py-0.5 text-hig-ok-text">
                            {logCount} wpilog
                          </span>
                        )}
                        {hootCount > 0 && (
                          <span className="rounded-full border border-hig-warn-border bg-hig-warn-surface px-2 py-0.5 text-hig-warn-text">
                            {hootCount} hoot
                          </span>
                        )}
                        {dsCount > 0 && (
                          <span className="rounded-full border border-hig-sep-subtle bg-hig-control px-2 py-0.5 text-hig-ink-secondary">
                            {dsCount} DS
                          </span>
                        )}
                        {videoCount > 0 && (
                          <span className="rounded-full border border-hig-active-border bg-hig-active-surface px-2 py-0.5 text-hig-active-text">
                            Field video
                          </span>
                        )}
                        {llCount > 0 && (
                          <span className="rounded-full border border-hig-sep-subtle bg-hig-surface-raised px-2 py-0.5 text-hig-ink-primary">
                            {llCount} LL
                          </span>
                        )}
                      </div>
                    </div>
                    <ChevronRight
                      className={`h-4 w-4 shrink-0 ${
                        isSelected ? "text-hig-brand" : "text-hig-ink-tertiary"
                      }`}
                    />
                  </PressableButton>
                );
              })}
              {filteredMatches.length === 0 && (
                <div className="py-10 text-center text-[14px] text-hig-ink-tertiary">
                  No matches found in {selectedEvent || "archive"}.
                </div>
              )}
            </div>
          </div>
          <div className="flex-1 lg:hidden" onClick={() => setDrawerOpen(false)} />
        </aside>

        {/* Main Viewer */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/* Segmented View Strip */}
          <div className="flex shrink-0 items-center justify-between gap-3 border-b border-hig-sep-hairline bg-hig-topbar/80 px-4 py-2.5">
            <div className="flex gap-1 overflow-x-auto rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1">
              {(
                [
                  ["telemetry", "Telemetry (AS Lite)", Activity],
                  ["field_video", `Field Video (${currentFieldVideos.length})`, Film],
                  ["limelight", `Limelight (${currentLimelights.length})`, Camera],
                  ["files", `Files (${selectedMatch?.files.length ?? 0})`, FileCode2],
                ] as const
              ).map(([key, label, Icon]) => (
                <PressableButton
                  key={key}
                  pressedScale={0.975}
                  onClick={() => setActiveTab(key)}
                  className={`inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control px-4 text-[14px] font-semibold hig-tabular ${
                    activeTab === key
                      ? "bg-hig-brand text-hig-ink-inverse shadow-hig-control"
                      : "text-hig-ink-secondary hig-hover-row"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  <span>{label}</span>
                </PressableButton>
              ))}
            </div>

            {currentLogs.length > 1 && (
              <select
                value={selectedLogPath}
                onChange={(e) => handleSelectLogFile(e.target.value)}
                aria-label="Select robot log file"
                className="h-11 max-w-xs rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3 font-mono text-[13px] text-hig-ink-primary outline-none focus:border-hig-active hig-tabular"
              >
                {currentLogs.map((l) => {
                  const full = `${selectedMatch!.event_dir}/${selectedMatch!.match_dir}/${l.relative_path}`;
                  return (
                    <option key={l.relative_path} value={full}>
                      {l.original_filename} ({formatBytes(l.size_bytes)})
                    </option>
                  );
                })}
              </select>
            )}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {!selectedMatch ? (
              <div className="flex h-full items-center justify-center p-8 text-center text-[15px] text-hig-ink-tertiary">
                Select an event and match to inspect `.wpilog` telemetry and match video.
              </div>
            ) : splitView ? (
              <div className="grid h-full grid-cols-1 lg:grid-cols-2">
                <div className="h-full min-h-[420px] border-r border-hig-sep-hairline">
                  {renderTelemetryPane(
                    ascopeReady,
                    selectedLogPath,
                    currentLogs,
                    encodedLogDownloadUrl,
                    iframeRef
                  )}
                </div>
                <div className="space-y-4 overflow-y-auto p-6">
                  <h3 className="font-mono text-[12px] font-bold uppercase tracking-[0.08em] text-hig-ink-tertiary">
                    Field &amp; Limelight Video
                  </h3>
                  {currentFieldVideos.map((v) => (
                    <div
                      key={v.relative_path}
                      className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                    >
                      <div className="mb-2 px-2 font-mono text-[13px] font-semibold text-hig-ink-secondary">
                        {v.original_filename}
                      </div>
                      <video
                        controls
                        playsInline
                        preload="metadata"
                        src={encodedMediaUrl(v.relative_path)}
                        className="w-full rounded-hig-tile bg-black"
                      />
                    </div>
                  ))}
                  {currentLimelights
                    .filter((f) => f.original_filename.endsWith(".mp4"))
                    .map((v) => (
                      <div
                        key={v.relative_path}
                        className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                      >
                        <div className="mb-2 px-2 font-mono text-[13px] font-semibold text-hig-active-text">
                          {v.relative_path}
                        </div>
                        <video
                          controls
                          playsInline
                          preload="metadata"
                          src={encodedMediaUrl(v.relative_path)}
                          className="w-full rounded-hig-tile bg-black"
                        />
                      </div>
                    ))}
                </div>
              </div>
            ) : (
              <>
                {activeTab === "telemetry" && (
                  <div className="h-full min-h-[480px]">
                    {renderTelemetryPane(
                      ascopeReady,
                      selectedLogPath,
                      currentLogs,
                      encodedLogDownloadUrl,
                      iframeRef
                    )}
                  </div>
                )}

                {activeTab === "field_video" && (
                  <div className="space-y-5 p-6">
                    {currentFieldVideos.length === 0 ? (
                      <div className="mx-auto max-w-2xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
                        No field-side video uploaded for {selectedMatch.display_name} yet.
                      </div>
                    ) : (
                      currentFieldVideos.map((v) => (
                        <div
                          key={v.relative_path}
                          className="mx-auto max-w-4xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                        >
                          <div className="mb-3 flex items-center justify-between px-3 pt-1">
                            <span className="font-mono text-[14px] font-semibold text-hig-ink-primary">
                              {v.original_filename}
                            </span>
                            <a
                              href={encodedMediaUrl(v.relative_path)}
                              download={v.original_filename}
                              className="hig-pressable hig-hover-surface inline-flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[13px] font-semibold text-hig-ink-primary hig-tabular"
                            >
                              <Download className="h-4 w-4 text-hig-ink-secondary" />
                              {formatBytes(v.size_bytes)}
                            </a>
                          </div>
                          <video
                            controls
                            playsInline
                            preload="metadata"
                            src={encodedMediaUrl(v.relative_path)}
                            className="w-full rounded-hig-tile bg-black"
                          />
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "limelight" && (
                  <div className="space-y-5 p-6">
                    {currentLimelights.length === 0 ? (
                      <div className="mx-auto max-w-2xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-8 text-center text-[15px] text-hig-ink-tertiary">
                        No Limelight clips uploaded for {selectedMatch.display_name} yet.
                      </div>
                    ) : (
                      currentLimelights.map((v) => {
                        const isMp4 = v.original_filename.toLowerCase().endsWith(".mp4");
                        return (
                          <div
                            key={v.relative_path}
                            className="mx-auto max-w-4xl rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card"
                          >
                            <div className="mb-3 flex items-center justify-between px-3 pt-1">
                              <span className="font-mono text-[14px] font-semibold text-hig-active-text">
                                {v.relative_path}
                              </span>
                              <a
                                href={encodedMediaUrl(v.relative_path)}
                                download={v.original_filename}
                                className="hig-pressable hig-hover-surface inline-flex h-11 items-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 font-mono text-[13px] font-semibold text-hig-ink-primary hig-tabular"
                              >
                                <Download className="h-4 w-4 text-hig-ink-secondary" />
                                Download ({formatBytes(v.size_bytes)})
                              </a>
                            </div>
                            {isMp4 ? (
                              <video
                                controls
                                playsInline
                                preload="metadata"
                                src={encodedMediaUrl(v.relative_path)}
                                className="w-full rounded-hig-tile bg-black"
                              />
                            ) : (
                              <div className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4 text-[14px] text-hig-ink-secondary">
                                Raw MJPEG `.avi` clip — download to view locally, or wait for Cart Hub FFmpeg `.mp4` transcode.
                              </div>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                )}

                {activeTab === "files" && (
                  <div className="mx-auto max-w-4xl p-6">
                    <div className="rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card">
                      {selectedMatch.files.map((f, idx) => {
                        const href =
                          f.category === "robot_log" ||
                          f.category === "hoot_log" ||
                          f.category === "ds_log"
                            ? encodedLogDownloadUrl(f.relative_path)
                            : encodedMediaUrl(f.relative_path);
                        return (
                          <div
                            key={f.relative_path}
                            className={`flex items-center justify-between gap-4 px-4 py-3.5 ${
                              idx < selectedMatch.files.length - 1
                                ? "border-b border-hig-sep-hairline"
                                : ""
                            }`}
                          >
                            <div className="min-w-0">
                              <div className="truncate font-mono text-[15px] font-semibold text-hig-ink-primary">
                                {f.relative_path}
                              </div>
                              <div className="font-mono text-[13px] text-hig-ink-tertiary hig-tabular">
                                {f.category} · {formatBytes(f.size_bytes)}
                              </div>
                            </div>
                            <a
                              href={href}
                              download={f.original_filename}
                              className="hig-pressable inline-flex h-11 shrink-0 items-center gap-2 rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
                            >
                              <Download className="h-4 w-4" />
                              Download
                            </a>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}

function renderTelemetryPane(
  ascopeReady: boolean | null,
  selectedLogPath: string,
  currentLogs: { relative_path: string; original_filename: string; size_bytes: number }[],
  encodedLogDownloadUrl: (rel: string) => string,
  iframeRef: React.RefObject<HTMLIFrameElement>
) {
  if (ascopeReady) {
    const src = selectedLogPath
      ? `/ascope/index.html?log=${encodeURIComponent(selectedLogPath)}`
      : "/ascope/index.html";
    return (
      <iframe
        ref={iframeRef}
        title="AdvantageScope Lite"
        src={src}
        className="h-full w-full border-0 bg-hig-canvas"
      />
    );
  }

  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-6 text-center">
      <div className="max-w-lg rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-6 shadow-hig-card">
        <h2 className="text-[20px] font-bold tracking-[-0.02em] text-hig-ink-primary">
          AdvantageScope Lite bundle not built yet
        </h2>
        <p className="mt-2 text-[14px] leading-relaxed text-hig-ink-secondary">
          Run{" "}
          <code className="rounded-hig-sm bg-hig-inset px-2 py-0.5 font-mono text-hig-active-text">
            npm run build:ascope
          </code>{" "}
          inside{" "}
          <code className="rounded-hig-sm bg-hig-inset px-2 py-0.5 font-mono text-hig-ink-primary">
            web-portal/
          </code>{" "}
          to compile and embed the browser AdvantageScope Lite viewer.
        </p>
        {currentLogs.length > 0 && (
          <div className="mt-4 space-y-2">
            {currentLogs.map((l) => (
              <a
                key={l.relative_path}
                href={encodedLogDownloadUrl(l.relative_path)}
                download={l.original_filename}
                className="hig-pressable flex h-12 items-center justify-between rounded-hig-control bg-hig-brand px-4 text-[14px] font-bold text-hig-ink-inverse shadow-hig-control"
              >
                <span className="truncate font-mono">{l.original_filename}</span>
                <span className="ml-3 shrink-0 font-mono hig-tabular">
                  {formatBytes(l.size_bytes)}
                </span>
              </a>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default App;
