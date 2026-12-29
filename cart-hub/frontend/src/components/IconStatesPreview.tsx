import {
  ChimeToggleButton,
  DsStatusButton,
  PitStatusButton,
  SystemCogButton,
  UsbFeedbackOverlay,
  UsbShuttleButton,
  type UsbVisualState,
} from "./TopBarControls";

const USB_SPECS: {
  state: UsbVisualState;
  role: string;
  roleClass: string;
  cue: string;
  title: string;
  desc: string;
}[] = [
  {
    state: "ready",
    role: "DEFAULT / READY",
    roleClass: "text-hig-ok-text",
    cue: "White · check · solid",
    title: "Ready to pull",
    desc: "All matches mirrored. Tap icon to cleanly unmount USB shuttle.",
  },
  {
    state: "syncing",
    role: "ACTIVE",
    roleClass: "text-hig-active-text",
    cue: "White · count · bar",
    title: "Syncing files",
    desc: "Badge shows files left; micro-bar tracks live transfer.",
  },
  {
    state: "missing",
    role: "CRITICAL",
    roleClass: "text-hig-err-text",
    cue: "Red · slash · cross",
    title: "No USB present",
    desc: "Drive absent. Diagonal slash + cross signals fault without color.",
  },
  {
    state: "ejected",
    role: "COMPLETE",
    roleClass: "text-hig-ink-primary",
    cue: "White · eject · raised",
    title: "Safe to unplug",
    desc: "Drive unmounted. Crew can pull shuttle immediately.",
  },
  {
    state: "disabled",
    role: "DISABLED",
    roleClass: "text-hig-ink-tertiary",
    cue: "Dashed · dash · 65%",
    title: "Mirroring off",
    desc: "Auto-mirror disabled in System. Dashed rim recedes clearly.",
  },
];

export function IconStatesPreview() {
  return (
    <div className="flex h-screen w-screen flex-col gap-5 overflow-hidden stars p-7 text-hig-ink-primary">
      {/* Header */}
      <div className="flex items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <span className="font-mono text-[12px] font-bold tracking-[0.1em] text-hig-brand">
            CART UI · STATE &amp; ERGONOMICS REFERENCE
          </span>
          <h1 className="text-[28px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
            USB shuttle &amp; top-bar control states
          </h1>
          <p className="text-[15px] text-hig-ink-secondary">
            All controls meet ≥ 52×52pt touch targets and pair color with icon, badge, and border-style cues.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <span className="rounded-full border border-hig-ok-border bg-hig-ok-surface px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-ok-text">
            Default / Ready
          </span>
          <span className="rounded-full border border-hig-active-border bg-hig-active-surface px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-active-text">
            Active
          </span>
          <span className="rounded-full bg-hig-inset px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-ink-tertiary">
            Disabled (dashed)
          </span>
          <span className="rounded-full border border-hig-err-border bg-hig-err-surface px-2.5 py-1.5 font-mono text-[11px] font-semibold text-hig-err-text">
            Warn / Critical
          </span>
        </div>
      </div>

      {/* USB Shuttle 5-State Spec Card */}
      <section className="flex flex-col gap-3 rounded-hig-card border border-hig-sep-hairline hig-glass p-3">
        <div className="flex items-center justify-between px-2 pt-1.5 pb-0.5">
          <h2 className="text-[18px] font-semibold tracking-[-0.01em] text-hig-ink-primary">
            USB shuttle icon states
          </h2>
          <span className="font-mono text-[13px] font-semibold text-hig-ink-tertiary hig-tabular">
            72 × 52 pt touch target
          </span>
        </div>

        <div className="grid grid-cols-5 gap-3">
          {USB_SPECS.map((u) => (
            <div
              key={u.state}
              className="flex h-[192px] flex-col gap-2.5 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-4"
            >
              <div className="flex items-center justify-between gap-2">
                <UsbShuttleButton state={u.state} />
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
              <p className="text-[13px] leading-[1.4] text-hig-ink-secondary">{u.desc}</p>
            </div>
          ))}
        </div>
      </section>

      {/* Bottom Split */}
      <div className="flex min-h-0 flex-1 gap-6">
        {/* Left: Secondary top-bar abstractions */}
        <section className="flex w-[636px] shrink-0 flex-col gap-3 rounded-hig-card border border-hig-sep-hairline hig-glass p-5">
          <h2 className="text-[18px] font-semibold tracking-[-0.01em] text-hig-ink-primary">
            Secondary top-bar abstractions
          </h2>
          <div className="flex flex-1 flex-col justify-between">
            <div className="flex items-center justify-between border-b border-hig-sep-hairline py-3.5">
              <div className="flex flex-col gap-1">
                <span className="text-[16px] font-semibold text-hig-ink-primary">
                  Pit Ethernet link
                </span>
                <span className="text-[13px] text-hig-ink-tertiary">
                  Online · Warning (1) · Offline · Disabled
                </span>
              </div>
              <div className="flex items-center gap-2.5">
                <PitStatusButton state="online" />
                <PitStatusButton state="pending" pendingCount={1} />
                <PitStatusButton state="offline" />
                <PitStatusButton state="disabled" />
              </div>
            </div>

            <div className="flex items-center justify-between border-b border-hig-sep-hairline py-3.5">
              <div className="flex flex-col gap-1">
                <span className="text-[16px] font-semibold text-hig-ink-primary">
                  Driver Station laptops
                </span>
                <span className="text-[13px] text-hig-ink-tertiary">
                  Ready · Syncing (2) · Connected (2) · Error · None (0)
                </span>
              </div>
              <div className="flex items-center gap-2">
                <DsStatusButton state="ready" count={2} />
                <DsStatusButton state="syncing" pendingFiles={2} />
                <DsStatusButton state="connected" count={2} />
                <DsStatusButton state="error" count={1} />
                <DsStatusButton state="none" />
              </div>
            </div>

            <div className="flex items-center justify-between py-3.5">
              <div className="flex flex-col gap-1">
                <span className="text-[16px] font-semibold text-hig-ink-primary">
                  Chimes &amp; System cog
                </span>
                <span className="text-[13px] text-hig-ink-tertiary">
                  Audio on / muted (dashed) · System default / active
                </span>
              </div>
              <div className="flex items-center gap-2.5">
                <ChimeToggleButton enabled={true} />
                <ChimeToggleButton enabled={false} />
                <SystemCogButton active={false} />
                <SystemCogButton active={true} />
              </div>
            </div>
          </div>
        </section>

        {/* Right: On-tap feedback overlays */}
        <section className="flex min-w-0 flex-1 flex-col gap-3.5 rounded-hig-card border border-hig-sep-hairline hig-glass p-5">
          <h2 className="text-[18px] font-semibold tracking-[-0.01em] text-hig-ink-primary">
            On-tap feedback (zero permanent clutter)
          </h2>
          <div className="flex flex-1 flex-col justify-between gap-3">
            <UsbFeedbackOverlay
              state="ejected"
              matchCount={14}
              onEject={() => {}}
              onRescan={() => {}}
              onDismiss={() => {}}
            />
            <UsbFeedbackOverlay
              state="syncing"
              matchCount={14}
              remainingFiles={3}
              progressPct={68}
              etaText="Estimating…"
              onEject={() => {}}
              onRescan={() => {}}
              onDismiss={() => {}}
            />
            <UsbFeedbackOverlay
              state="missing"
              matchCount={14}
              onEject={() => {}}
              onRescan={() => {}}
              onDismiss={() => {}}
            />
          </div>
        </section>
      </div>
    </div>
  );
}
