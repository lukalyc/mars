import {
  PitCartLinkButton,
  PitDriveSyncButton,
  PitFeedbackOverlay,
  PitFfmpegButton,
  PitShuttleButton,
  type PitShuttleVisualState,
} from "./PitTopBarControls";

const SHUTTLE_SPECS: {
  state: PitShuttleVisualState;
  role: string;
  roleClass: string;
  cue: string;
  title: string;
  desc: string;
}[] = [
  {
    state: "safe_to_remove",
    role: "DEFAULT / READY",
    roleClass: "text-hig-ok-text",
    cue: "Green · check icon · solid",
    title: "Safe to remove",
    desc: "All sneakernet bundles verified on Pit NVMe. Return USB drive to robot cart.",
  },
  {
    state: "syncing",
    role: "ACTIVE",
    roleClass: "text-hig-active-text",
    cue: "Blue · count · micro-bar",
    title: "Copying from shuttle",
    desc: "Badge tracks remaining bundles while bottom micro-bar shows live transfer.",
  },
  {
    state: "missing",
    role: "CRITICAL",
    roleClass: "text-hig-err-text",
    cue: "Red · slash · cross icon",
    title: "Shuttle fault / absent",
    desc: "Drive absent or read error. Diagonal slash + cross signals fault without color.",
  },
  {
    state: "disabled",
    role: "DISABLED / IDLE",
    roleClass: "text-hig-ink-tertiary",
    cue: "Dashed · dash · 65%",
    title: "No shuttle inserted",
    desc: "Idle sneakernet slot when Pit Ethernet handles sync. Dashed rim recedes.",
  },
];

export function PitStatesPreview() {
  return (
    <div className="flex h-screen w-screen flex-col gap-5 overflow-y-auto bg-hig-canvas p-7 text-hig-ink-primary">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <span className="font-mono text-[12px] font-bold tracking-[0.1em] text-hig-brand">
            APPLE HIG · PIT PIPELINE STATE SPEC
          </span>
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            Pit top-bar pipeline &amp; overlay states
          </h1>
          <p className="text-[15px] text-hig-ink-secondary">
            Conforms 100% to Cart UI standards: ≥ 52×52pt targets, clean Lucide vector badges, and 4-tier non-color states.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <span className="rounded-full border border-hig-ok-border bg-hig-ok-surface px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-ok-text">
            Default / Ready
          </span>
          <span className="rounded-full border border-hig-active-border bg-hig-active-surface px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-active-text">
            Active
          </span>
          <span className="rounded-full border border-dashed border-hig-sep-subtle bg-hig-inset px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-ink-tertiary">
            Disabled (dashed)
          </span>
          <span className="rounded-full border border-hig-err-border bg-hig-err-surface px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-err-text">
            Warn / Critical
          </span>
        </div>
      </div>

      {/* USB Shuttle 4-Column Spec Card */}
      <section className="flex shrink-0 flex-col gap-3 rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-3 shadow-hig-card">
        <div className="flex items-center justify-between px-2 pt-1.5 pb-0.5">
          <h2 className="text-[18px] font-semibold text-hig-ink-primary">
            USB shuttle icon states (shared domain vector · clean Lucide badges)
          </h2>
          <span className="font-mono text-[13px] font-semibold text-hig-ink-tertiary hig-tabular">
            72 × 52 pt touch target
          </span>
        </div>

        <div className="grid grid-cols-4 gap-3">
          {SHUTTLE_SPECS.map((u) => (
            <div
              key={u.state}
              className="flex min-h-[196px] flex-col gap-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4"
            >
              <div className="flex items-center justify-between gap-2">
                <PitShuttleButton state={u.state} />
                <span
                  className={`font-mono text-[10px] font-bold tracking-[0.06em] ${u.roleClass}`}
                >
                  {u.role}
                </span>
              </div>
              <div className="text-[16px] font-bold text-hig-ink-primary">{u.title}</div>
              <div className="font-mono text-[12px] font-semibold text-hig-ink-tertiary">
                {u.cue}
              </div>
              <p className="text-[13px] leading-[1.45] text-hig-ink-secondary">{u.desc}</p>
            </div>
          ))}
        </div>
      </section>

      {/* Bottom Split */}
      <div className="flex min-h-0 flex-1 gap-6">
        <section className="flex w-[700px] shrink-0 flex-col gap-3 rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-5 shadow-hig-card">
          <h2 className="text-[18px] font-semibold text-hig-ink-primary">
            Top-bar pipeline abstractions (replaces 4 status cards)
          </h2>
          <div className="flex flex-1 flex-col justify-between">
            <div className="flex items-center justify-between border-b border-hig-sep-hairline py-3.5">
              <div className="flex flex-col gap-1">
                <span className="text-[16px] font-semibold text-hig-ink-primary">
                  Cart Ethernet link
                </span>
                <span className="text-[13px] text-hig-ink-tertiary">
                  Online · Pulling (2) · Waiting · Disabled
                </span>
              </div>
              <div className="flex items-center gap-2.5">
                <PitCartLinkButton state="online" />
                <PitCartLinkButton state="syncing" count={2} />
                <PitCartLinkButton state="waiting" />
                <PitCartLinkButton state="disabled" />
              </div>
            </div>

            <div className="flex items-center justify-between border-b border-hig-sep-hairline py-3.5">
              <div className="flex flex-col gap-1">
                <span className="text-[16px] font-semibold text-hig-ink-primary">
                  FFmpeg H.264 transcoder
                </span>
                <span className="text-[13px] text-hig-ink-tertiary">
                  Ready · Converting (1) · Missing binary · Idle
                </span>
              </div>
              <div className="flex items-center gap-2.5">
                <PitFfmpegButton state="ready" />
                <PitFfmpegButton state="transcoding" queuedCount={1} />
                <PitFfmpegButton state="missing" />
                <PitFfmpegButton state="disabled" />
              </div>
            </div>

            <div className="flex items-center justify-between py-3.5">
              <div className="flex flex-col gap-1">
                <span className="text-[16px] font-semibold text-hig-ink-primary">
                  Google Shared Drive (rclone)
                </span>
                <span className="text-[13px] text-hig-ink-tertiary">
                  Synced · Uploading (1) · Fault · Offline
                </span>
              </div>
              <div className="flex items-center gap-2.5">
                <PitDriveSyncButton state="synced" />
                <PitDriveSyncButton state="uploading" pendingCount={1} />
                <PitDriveSyncButton state="attention" />
                <PitDriveSyncButton state="disabled" />
              </div>
            </div>
          </div>
        </section>

        <section className="flex min-w-0 flex-1 flex-col gap-3.5 rounded-hig-card border border-hig-sep-hairline bg-hig-surface p-5 shadow-hig-card">
          <h2 className="text-[18px] font-semibold text-hig-ink-primary">
            On-tap feedback &amp; toasts (zero permanent clutter)
          </h2>
          <div className="flex flex-1 flex-col justify-between gap-3">
            <PitFeedbackOverlay kind="shuttle_safe" matchCount={14} />
            <PitFeedbackOverlay
              kind="drive_uploading"
              activeFile="P15_field.mp4"
              pendingCount={1}
              failedCount={0}
              progressPct={72}
            />
            <PitFeedbackOverlay kind="drive_fault" pendingCount={2} failedCount={0} />
          </div>
        </section>
      </div>
    </div>
  );
}
