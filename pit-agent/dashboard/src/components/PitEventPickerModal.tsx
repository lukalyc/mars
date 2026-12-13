import { useState } from "react";
import { Calendar, Check, Sparkles, Wrench, X } from "lucide-react";
import { PressableButton } from "../motion/spring";
import type { TbaEventSummary } from "../types";

interface Props {
  activeEventCode: string;
  events: TbaEventSummary[];
  onClose: () => void;
  onSelectEvent: (
    eventCode: string | null,
    mode: "auto" | "manual",
    seasonYear?: number
  ) => Promise<void>;
}

export function PitEventPickerModal({
  activeEventCode,
  events,
  onClose,
  onSelectEvent,
}: Props) {
  const [saving, setSaving] = useState(false);
  const [customCode, setCustomCode] = useState("");

  const handlePick = async (
    code: string | null,
    mode: "auto" | "manual",
    year?: number
  ) => {
    setSaving(true);
    try {
      await onSelectEvent(code, mode, year);
      onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[85vh] w-full max-w-lg flex-col rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              Select active event
            </h2>
            <p className="text-[13px] text-hig-ink-secondary">
              Synced automatically down to the Cart Hub.
            </p>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Close event picker"
            className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        <div className="flex-1 space-y-2.5 overflow-y-auto rounded-hig-tile border border-hig-sep-hairline bg-hig-inset p-3">
          <PressableButton
            disabled={saving}
            onClick={() => handlePick(null, "auto")}
            className="flex w-full items-center justify-between gap-3 rounded-hig-control border border-hig-active-border bg-hig-active-surface px-4 py-3 text-left text-hig-active-text"
          >
            <div className="flex items-center gap-2.5">
              <Sparkles className="h-4 w-4 shrink-0" />
              <div>
                <div className="text-[14px] font-bold">Auto-detect from TBA / dates</div>
                <div className="text-[12px] text-hig-ink-secondary">
                  Automatically selects today&apos;s competition or Practice/Shop
                </div>
              </div>
            </div>
          </PressableButton>

          {events.map((ev) => {
            const isActive = ev.event_code.toUpperCase() === activeEventCode.toUpperCase();
            return (
              <PressableButton
                key={ev.event_key}
                disabled={saving}
                onClick={() => handlePick(ev.event_code, "manual", ev.year)}
                className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3 text-left ${
                  isActive
                    ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                    : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
                }`}
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[15px] font-bold hig-tabular">
                      {ev.event_code}
                    </span>
                    <span className="truncate text-[14px] font-semibold">
                      {ev.short_name || ev.name}
                    </span>
                  </div>
                  <div
                    className={`mt-0.5 flex items-center gap-1.5 text-[12px] ${
                      isActive ? "text-hig-ink-inverse/80" : "text-hig-ink-tertiary"
                    }`}
                  >
                    <Calendar className="h-3.5 w-3.5 shrink-0" />
                    <span>
                      {ev.start_date} – {ev.end_date}
                    </span>
                  </div>
                </div>
                {isActive && <Check className="h-5 w-5 shrink-0" />}
              </PressableButton>
            );
          })}

          <PressableButton
            disabled={saving}
            onClick={() => handlePick("TEST", "manual")}
            className={`flex w-full items-center justify-between gap-3 rounded-hig-control border px-4 py-3 text-left ${
              activeEventCode.toUpperCase() === "TEST"
                ? "border-hig-brand bg-hig-brand text-hig-ink-inverse"
                : "border-hig-sep-hairline bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
            }`}
          >
            <div className="flex items-center gap-2.5">
              <Wrench className="h-4 w-4 shrink-0" />
              <span className="text-[14px] font-semibold">Practice / Shop (TEST)</span>
            </div>
            {activeEventCode.toUpperCase() === "TEST" && <Check className="h-5 w-5 shrink-0" />}
          </PressableButton>
        </div>

        <div className="mt-4 flex items-center gap-2">
          <input
            value={customCode}
            onChange={(e) => setCustomCode(e.target.value.toUpperCase())}
            placeholder="Custom event code (e.g. TXHOU)"
            maxLength={16}
            className="h-11 flex-1 rounded-hig-control border border-hig-sep-subtle bg-hig-inset px-4 font-mono text-[14px] font-bold text-hig-ink-primary outline-none focus:border-hig-active"
          />
          <PressableButton
            disabled={!customCode.trim() || saving}
            onClick={() => handlePick(customCode.trim(), "manual")}
            className="hig-btn-primary h-11 rounded-hig-control px-5 text-[14px]"
          >
            Set Event
          </PressableButton>
        </div>
      </div>
    </div>
  );
}
