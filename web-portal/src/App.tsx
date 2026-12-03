import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  Camera,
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
          const firstLog = first.files.find((f) => f.category === "robot_log");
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
    const logs = match.files.filter((f) => f.category === "robot_log");
    const firstLog = logs[0];
    const logRel = firstLog
      ? `${match.event_dir}/${match.match_dir}/${firstLog.relative_path}`
      : "";
    setSelectedLogPath(logRel);
    if (logRel && iframeRef.current?.contentWindow) {
      iframeRef.current.contentWindow.postMessage({ type: "open-log", file: logRel }, "*");
    }
  };

  const handleSelectLogFile = (logPath: string) => {
    setSelectedLogPath(logPath);
    if (iframeRef.current?.contentWindow) {
      iframeRef.current.contentWindow.postMessage({ type: "open-log", file: logPath }, "*");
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

  const currentLogs = selectedMatch?.files.filter((f) => f.category === "robot_log") ?? [];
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
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-4">
        <form
          onSubmit={submitAccessCode}
          className="w-full max-w-sm rounded-2xl border border-slate-800 bg-slate-900 p-6 shadow-2xl"
        >
          <div className="mb-4 flex items-center gap-3">
            <div className="rounded-xl bg-amber-400/20 p-2.5 text-amber-400">
              <Lock className="h-6 w-6" />
            </div>
            <div>
              <div className="text-xs font-bold uppercase tracking-wider text-amber-400">
                Team 118 Robonauts
              </div>
              <h1 className="text-lg font-black text-white">Match Telemetry Portal</h1>
            </div>
          </div>
          <label className="block text-xs font-bold uppercase text-slate-400">
            Team Access Code
          </label>
          <input
            type="password"
            value={accessCode}
            onChange={(e) => setAccessCode(e.target.value)}
            placeholder="Enter code"
            className="mt-1.5 w-full rounded-xl border border-slate-700 bg-slate-950 px-4 py-3 text-white outline-none focus:border-sky-500"
          />
          {authError && <p className="mt-2 text-xs font-semibold text-rose-400">{authError}</p>}
          <button
            type="submit"
            className="mt-4 h-12 w-full rounded-xl bg-amber-400 font-black text-slate-950 hover:bg-amber-300"
          >
            Unlock Portal
          </button>
        </form>
      </div>
    );
  }

  return (
    <div className="flex h-screen w-screen flex-col bg-slate-950 text-slate-100">
      {/* Header */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-slate-800 bg-slate-900 px-4 py-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => setDrawerOpen(true)}
            className="flex h-10 w-10 items-center justify-center rounded-xl bg-slate-800 text-slate-200 lg:hidden"
          >
            <Menu className="h-5 w-5" />
          </button>
          <span className="rounded-lg bg-amber-400 px-2.5 py-1 text-xs font-black text-slate-950">
            118
          </span>
          <div>
            <h1 className="text-base font-black text-white md:text-lg">
              AdvantageScope Match Portal
            </h1>
            {selectedMatch && (
              <p className="text-xs text-slate-400">
                Viewing <span className="font-bold text-sky-300">{selectedMatch.event_dir}</span> ·{" "}
                <span className="font-bold text-white">{selectedMatch.display_name}</span>
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <select
            value={selectedEvent}
            onChange={(e) => setSelectedEvent(e.target.value)}
            className="h-10 rounded-xl border border-slate-700 bg-slate-950 px-3 text-sm font-bold text-white outline-none"
          >
            {events.length === 0 && <option value="">No Events Found</option>}
            {events.map((ev) => (
              <option key={ev} value={ev}>
                {ev}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => selectedEvent && loadMatches(selectedEvent)}
            className="flex h-10 w-10 items-center justify-center rounded-xl border border-slate-700 bg-slate-800 text-slate-200 hover:bg-slate-700"
            title="Refresh Matches"
          >
            <RefreshCw className={`h-4 w-4 ${loadingMatches ? "animate-spin" : ""}`} />
          </button>

          <button
            type="button"
            onClick={() => setSplitView((v) => !v)}
            className={`hidden h-10 items-center gap-1.5 rounded-xl border px-3 text-xs font-bold lg:inline-flex ${
              splitView
                ? "border-sky-500 bg-sky-950/60 text-sky-300"
                : "border-slate-700 bg-slate-800 text-slate-300"
            }`}
          >
            <Columns2 className="h-4 w-4" />
            Split View
          </button>
        </div>
      </header>

      <div className="flex min-h-0 flex-1">
        {/* Sidebar (Desktop permanent, Mobile drawer) */}
        <aside
          className={`${
            drawerOpen ? "fixed inset-0 z-50 flex bg-slate-950/80 lg:static lg:bg-transparent" : "hidden lg:flex"
          } w-full shrink-0 lg:w-80`}
        >
          <div className="flex h-full w-80 flex-col border-r border-slate-800 bg-slate-900 p-3">
            <div className="mb-3 flex items-center gap-2">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-slate-500" />
                <input
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Filter matches (Q42, E11...)"
                  className="h-9 w-full rounded-xl border border-slate-700 bg-slate-950 pr-3 pl-9 text-sm text-white outline-none focus:border-sky-500"
                />
              </div>
              <button
                type="button"
                onClick={() => setDrawerOpen(false)}
                className="flex h-9 w-9 items-center justify-center rounded-xl bg-slate-800 lg:hidden"
              >
                <X className="h-4 w-4" />
              </button>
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
                  <button
                    key={m.bundle_id}
                    type="button"
                    onClick={() => handleSelectMatch(m)}
                    className={`w-full rounded-xl border p-3 text-left transition ${
                      isSelected
                        ? "border-sky-500 bg-sky-950/40"
                        : "border-slate-800 bg-slate-950/70 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="text-base font-black text-white">{m.display_name}</span>
                      <span className="text-xs font-semibold text-slate-400">{m.event_code}</span>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-1.5 text-[11px] font-bold">
                      {logCount > 0 && (
                        <span className="rounded bg-emerald-500/20 px-2 py-0.5 text-emerald-300">
                          {logCount} wpilog
                        </span>
                      )}
                      {hootCount > 0 && (
                        <span className="rounded bg-amber-500/20 px-2 py-0.5 text-amber-300">
                          {hootCount} hoot
                        </span>
                      )}
                      {dsCount > 0 && (
                        <span className="rounded bg-slate-700/80 px-2 py-0.5 text-slate-200">
                          {dsCount} DS
                        </span>
                      )}
                      {videoCount > 0 && (
                        <span className="rounded bg-sky-500/20 px-2 py-0.5 text-sky-300">
                          Field Video
                        </span>
                      )}
                      {llCount > 0 && (
                        <span className="rounded bg-violet-500/20 px-2 py-0.5 text-violet-300">
                          {llCount} LL
                        </span>
                      )}
                    </div>
                  </button>
                );
              })}
              {filteredMatches.length === 0 && (
                <div className="py-10 text-center text-sm text-slate-500">
                  No matches found in {selectedEvent || "archive"}.
                </div>
              )}
            </div>
          </div>
          <div className="flex-1 lg:hidden" onClick={() => setDrawerOpen(false)} />
        </aside>

        {/* Main Viewer */}
        <main className="flex min-w-0 flex-1 flex-col">
          {/* Tabs (hidden when desktop split view is active on telemetry/video) */}
          <div className="flex shrink-0 items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/70 px-3 py-2">
            <div className="flex gap-1.5 overflow-x-auto">
              {(
                [
                  ["telemetry", "Telemetry (AS Lite)", Activity],
                  ["field_video", `Field Video (${currentFieldVideos.length})`, Film],
                  ["limelight", `Limelight (${currentLimelights.length})`, Camera],
                  ["files", `Files (${selectedMatch?.files.length ?? 0})`, FileCode2],
                ] as const
              ).map(([key, label, Icon]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setActiveTab(key)}
                  className={`inline-flex shrink-0 items-center gap-1.5 rounded-xl px-3 py-2 text-xs font-bold transition md:text-sm ${
                    activeTab === key
                      ? "bg-sky-500 text-slate-950"
                      : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </button>
              ))}
            </div>

            {currentLogs.length > 1 && (
              <select
                value={selectedLogPath}
                onChange={(e) => handleSelectLogFile(e.target.value)}
                className="h-9 max-w-xs rounded-lg border border-slate-700 bg-slate-950 px-2 font-mono text-xs text-slate-200"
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
              <div className="flex h-full items-center justify-center p-8 text-center text-slate-500">
                Select an event and match to inspect `.wpilog` telemetry and match video.
              </div>
            ) : splitView ? (
              <div className="grid h-full grid-cols-1 lg:grid-cols-2">
                <div className="h-full min-h-[420px] border-r border-slate-800">
                  {renderTelemetryPane(ascopeReady, selectedLogPath, currentLogs, encodedLogDownloadUrl, iframeRef)}
                </div>
                <div className="space-y-4 overflow-y-auto p-4">
                  <h3 className="text-sm font-black uppercase tracking-wider text-slate-400">
                    Field & Limelight Video
                  </h3>
                  {currentFieldVideos.map((v) => (
                    <div key={v.relative_path} className="rounded-xl border border-slate-800 bg-slate-900 p-3">
                      <div className="mb-2 text-xs font-bold text-slate-300">{v.original_filename}</div>
                      <video
                        controls
                        playsInline
                        preload="metadata"
                        src={encodedMediaUrl(v.relative_path)}
                        className="w-full rounded-lg bg-black"
                      />
                    </div>
                  ))}
                  {currentLimelights
                    .filter((f) => f.original_filename.endsWith(".mp4"))
                    .map((v) => (
                      <div key={v.relative_path} className="rounded-xl border border-slate-800 bg-slate-900 p-3">
                        <div className="mb-2 text-xs font-bold text-violet-300">{v.relative_path}</div>
                        <video
                          controls
                          playsInline
                          preload="metadata"
                          src={encodedMediaUrl(v.relative_path)}
                          className="w-full rounded-lg bg-black"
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
                  <div className="space-y-4 p-4">
                    {currentFieldVideos.length === 0 ? (
                      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center text-slate-400">
                        No field-side video uploaded for {selectedMatch.display_name} yet.
                      </div>
                    ) : (
                      currentFieldVideos.map((v) => (
                        <div
                          key={v.relative_path}
                          className="mx-auto max-w-4xl rounded-2xl border border-slate-800 bg-slate-900 p-4"
                        >
                          <div className="mb-3 flex items-center justify-between">
                            <span className="font-mono text-sm font-bold text-white">
                              {v.original_filename}
                            </span>
                            <a
                              href={encodedMediaUrl(v.relative_path)}
                              download={v.original_filename}
                              className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-bold text-slate-200"
                            >
                              <Download className="h-3.5 w-3.5" />
                              {formatBytes(v.size_bytes)}
                            </a>
                          </div>
                          <video
                            controls
                            playsInline
                            preload="metadata"
                            src={encodedMediaUrl(v.relative_path)}
                            className="w-full rounded-xl bg-black"
                          />
                        </div>
                      ))
                    )}
                  </div>
                )}

                {activeTab === "limelight" && (
                  <div className="space-y-4 p-4">
                    {currentLimelights.length === 0 ? (
                      <div className="rounded-2xl border border-slate-800 bg-slate-900 p-8 text-center text-slate-400">
                        No Limelight clips uploaded for {selectedMatch.display_name} yet.
                      </div>
                    ) : (
                      currentLimelights.map((v) => {
                        const isMp4 = v.original_filename.toLowerCase().endsWith(".mp4");
                        return (
                          <div
                            key={v.relative_path}
                            className="mx-auto max-w-4xl rounded-2xl border border-slate-800 bg-slate-900 p-4"
                          >
                            <div className="mb-3 flex items-center justify-between">
                              <span className="font-mono text-sm font-bold text-violet-300">
                                {v.relative_path}
                              </span>
                              <a
                                href={encodedMediaUrl(v.relative_path)}
                                download={v.original_filename}
                                className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-bold text-slate-200"
                              >
                                <Download className="h-3.5 w-3.5" />
                                Download ({formatBytes(v.size_bytes)})
                              </a>
                            </div>
                            {isMp4 ? (
                              <video
                                controls
                                playsInline
                                preload="metadata"
                                src={encodedMediaUrl(v.relative_path)}
                                className="w-full rounded-xl bg-black"
                              />
                            ) : (
                              <div className="rounded-xl bg-slate-950 p-4 text-xs text-slate-400">
                                Raw MJPEG `.avi` clip — download to view locally, or wait for Pit PC FFmpeg `.mp4` transcode.
                              </div>
                            )}
                          </div>
                        );
                      })
                    )}
                  </div>
                )}

                {activeTab === "files" && (
                  <div className="mx-auto max-w-4xl space-y-2 p-4">
                    {selectedMatch.files.map((f) => {
                      const href =
                        f.category === "robot_log" ||
                        f.category === "hoot_log" ||
                        f.category === "ds_log"
                          ? encodedLogDownloadUrl(f.relative_path)
                          : encodedMediaUrl(f.relative_path);
                      return (
                        <div
                          key={f.relative_path}
                          className="flex items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900 px-4 py-3"
                        >
                          <div className="min-w-0">
                            <div className="truncate font-mono text-sm text-white">
                              {f.relative_path}
                            </div>
                            <div className="text-xs text-slate-400">
                              {f.category} · {formatBytes(f.size_bytes)}
                            </div>
                          </div>
                          <a
                            href={href}
                            download={f.original_filename}
                            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-sky-500 px-3.5 py-2 text-xs font-black text-slate-950"
                          >
                            <Download className="h-4 w-4" />
                            Download
                          </a>
                        </div>
                      );
                    })}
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
        className="h-full w-full border-0 bg-slate-950"
      />
    );
  }

  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 p-6 text-center">
      <div className="max-w-lg rounded-2xl border border-slate-800 bg-slate-900 p-6">
        <h2 className="text-lg font-black text-white">AdvantageScope Lite Bundle Not Built Yet</h2>
        <p className="mt-2 text-sm text-slate-400">
          Run <code className="rounded bg-slate-950 px-2 py-0.5 text-sky-300">npm run build:ascope</code> inside{" "}
          <code className="rounded bg-slate-950 px-2 py-0.5 text-slate-300">web-portal/</code> to compile and embed the browser AdvantageScope Lite viewer.
        </p>
        {currentLogs.length > 0 && (
          <div className="mt-4 space-y-2">
            {currentLogs.map((l) => (
              <a
                key={l.relative_path}
                href={encodedLogDownloadUrl(l.relative_path)}
                download={l.original_filename}
                className="flex items-center justify-between rounded-xl bg-sky-500 px-4 py-3 text-sm font-black text-slate-950"
              >
                <span className="truncate font-mono">{l.original_filename}</span>
                <span className="ml-3 shrink-0">{formatBytes(l.size_bytes)}</span>
              </a>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default App;
