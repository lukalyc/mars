import { useCallback, useEffect, useState } from "react";
import { Delete, Wrench, X } from "lucide-react";
import { PressableButton } from "../motion/spring";

interface Props {
  title: string;
  initialEventCode: string;
  initialMatchLabel: string;
  onSelectTestRun?: () => Promise<boolean | void>;
  onClose: () => void;
  onSubmit: (matchLabel: string, eventCode: string) => Promise<boolean | void>;
}

export function PitMatchPickerModal({
  title,
  initialEventCode,
  initialMatchLabel,
  onSelectTestRun,
  onClose,
  onSubmit,
}: Props) {
  const initialType = /^(P|Q|E)/i.exec(initialMatchLabel)?.[1]?.toUpperCase() as
    | "P"
    | "Q"
    | "E"
    | undefined;
  const initialDigits = /\d+/.exec(initialMatchLabel)?.[0] ?? "";

  const [matchType, setMatchType] = useState<"P" | "Q" | "E">(initialType ?? "Q");
  const [digits, setDigits] = useState<string>(initialDigits);
  const [eventCode, setEventCode] = useState<string>(initialEventCode);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const appendDigit = useCallback((d: string) => {
    setDigits((prev) => (prev.length >= 3 ? prev : prev === "0" ? d : prev + d));
  }, []);

  const handleSave = useCallback(async () => {
    if (!digits || Number(digits) <= 0 || saving) return;
    const targetLabel = `${matchType}${Number(digits)}`;
    setSaving(true);
    setError(null);
    try {
      const ok = await onSubmit(
        targetLabel,
        eventCode.trim().replace(/\s+/g, "_") || initialEventCode
      );
      if (ok !== false) {
        onClose();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save match assignment.");
    } finally {
      setSaving(false);
    }
  }, [digits, saving, matchType, onSubmit, eventCode, initialEventCode, onClose]);

  const handleTestRun = async () => {
    if (!onSelectTestRun) return;
    setSaving(true);
    setError(null);
    try {
      const ok = await onSelectTestRun();
      if (ok !== false) {
        onClose();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not move to Test Run.");
    } finally {
      setSaving(false);
    }
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      const tag = target?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        return;
      }
      if (/^[0-9]$/.test(e.key)) {
        e.preventDefault();
        appendDigit(e.key);
      } else if (e.key === "Backspace") {
        e.preventDefault();
        setDigits((d) => d.slice(0, -1));
      } else if (e.key === "Enter") {
        e.preventDefault();
        void handleSave();
      } else if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [appendDigit, handleSave, onClose]);

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[88vh] w-full max-w-lg flex-col overflow-y-auto rounded-hig-card border border-hig-sep-subtle hig-glass p-6 text-left">
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
              {title}
            </h2>
            <div className="font-mono text-[13px] text-hig-ink-tertiary">
              Event: {eventCode || initialEventCode}
            </div>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Close match picker"
            className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        <div className="mb-4 grid grid-cols-3 gap-3">
          <div className="col-span-2 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-3 text-left">
            <div className="text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              Match
            </div>
            <div className="font-mono text-[36px] font-bold leading-tight tracking-[-0.03em] text-hig-active hig-tabular">
              {matchType}
              {digits || "_"}
            </div>
          </div>
          <label className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-3.5 py-3 text-left focus-within:border-hig-active">
            <span className="block text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              Event
            </span>
            <input
              value={eventCode}
              onChange={(e) => setEventCode(e.target.value)}
              className="mt-1.5 w-full bg-transparent font-mono text-[18px] font-bold text-hig-ink-primary outline-none"
              maxLength={24}
            />
          </label>
        </div>

        <div className="mb-4 grid grid-cols-3 gap-2 rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1.5">
          {(
            [
              ["P", "Practice"],
              ["Q", "Quals"],
              ["E", "Elims"],
            ] as const
          ).map(([code, label]) => (
            <PressableButton
              key={code}
              onClick={() => setMatchType(code)}
              className={`h-11 rounded-hig-control text-[14px] font-bold ${
                matchType === code
                  ? "bg-hig-brand text-hig-ink-inverse"
                  : "text-hig-ink-secondary hig-hover-row"
              }`}
            >
              {code} {label}
            </PressableButton>
          ))}
        </div>

        <div className="grid grid-cols-3 gap-2">
          {["1", "2", "3", "4", "5", "6", "7", "8", "9", "CLR", "0", "DEL"].map((key) => (
            <PressableButton
              key={key}
              onClick={() => {
                if (key === "CLR") setDigits("");
                else if (key === "DEL") setDigits((d) => d.slice(0, -1));
                else appendDigit(key);
              }}
              className="flex h-12 items-center justify-center rounded-hig-control bg-hig-surface-raised font-mono text-[20px] font-bold text-hig-ink-primary hig-hover-surface hig-tabular"
            >
              {key === "DEL" ? <Delete className="h-5 w-5" /> : key}
            </PressableButton>
          ))}
        </div>

        {error && (
          <div
            role="alert"
            className="mt-4 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-3.5 py-2.5 text-[13px] font-semibold text-hig-err-text"
          >
            {error}
          </div>
        )}

        <PressableButton
          disabled={!digits || Number(digits) <= 0 || saving}
          onClick={handleSave}
          className="hig-btn-primary mt-4 flex h-12 w-full items-center justify-center rounded-hig-control text-[16px]"
        >
          {saving ? "Saving…" : `Save ${matchType}${digits || ""}`}
        </PressableButton>

        {onSelectTestRun && (
          <PressableButton
            disabled={saving}
            onClick={handleTestRun}
            className="mt-3 flex h-11 w-full items-center justify-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-[14px] font-semibold text-hig-ink-primary hig-hover-surface"
          >
            <Wrench className="h-4 w-4" />
            <span>Move to Practice / Test Run (Local only)</span>
          </PressableButton>
        )}
      </div>
    </div>
  );
}
