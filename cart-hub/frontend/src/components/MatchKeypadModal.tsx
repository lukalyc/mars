import { useState } from "react";
import { Delete, X } from "lucide-react";
import { PressableButton } from "./PressableButton";

interface Props {
  title: string;
  initialEventCode: string;
  initialMatchLabel: string;
  onClose: () => void;
  onSubmit: (matchLabel: string, eventCode: string) => Promise<void>;
}

export function MatchKeypadModal({
  title,
  initialEventCode,
  initialMatchLabel,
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

  const appendDigit = (d: string) => {
    setDigits((prev) => (prev.length >= 3 ? prev : prev === "0" ? d : prev + d));
  };

  const handleSave = async () => {
    if (!digits || Number(digits) <= 0) return;
    setSaving(true);
    try {
      await onSubmit(
        `${matchType}${Number(digits)}`,
        eventCode.trim().toUpperCase() || initialEventCode
      );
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
      <div className="hig-modal-sheet w-full max-w-lg rounded-hig-card border border-hig-sep-subtle bg-hig-surface p-6 text-left shadow-hig-overlay">
        <div className="mb-5 flex items-center justify-between gap-3">
          <h2 className="text-[22px] font-bold tracking-[-0.02em] text-hig-ink-primary">
            {title}
          </h2>
          <PressableButton
            onClick={onClose}
            aria-label="Close match keypad"
            className="flex h-12 w-12 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised text-hig-ink-primary shadow-hig-control hig-hover-surface"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        <div className="mb-4 grid grid-cols-3 gap-3">
          <div className="col-span-2 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-3 text-left">
            <div className="text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              Match
            </div>
            <div className="font-mono text-[40px] font-extrabold leading-tight tracking-[-0.03em] text-hig-active hig-tabular">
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
              onChange={(e) => setEventCode(e.target.value.toUpperCase())}
              className="mt-1.5 w-full bg-transparent font-mono text-[18px] font-bold text-hig-ink-primary outline-none"
              maxLength={10}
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
              className={`h-12 rounded-hig-control text-[15px] font-bold ${
                matchType === code
                  ? "bg-hig-brand text-hig-ink-inverse shadow-hig-control"
                  : "text-hig-ink-secondary hig-hover-row"
              }`}
            >
              {code} {label}
            </PressableButton>
          ))}
        </div>

        <div className="grid grid-cols-3 gap-2.5">
          {["1", "2", "3", "4", "5", "6", "7", "8", "9", "CLR", "0", "DEL"].map((key) => (
            <PressableButton
              key={key}
              onClick={() => {
                if (key === "CLR") setDigits("");
                else if (key === "DEL") setDigits((d) => d.slice(0, -1));
                else appendDigit(key);
              }}
              className="flex h-14 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised font-mono text-[22px] font-bold text-hig-ink-primary shadow-hig-control hig-hover-surface hig-tabular"
            >
              {key === "DEL" ? <Delete className="h-6 w-6" /> : key}
            </PressableButton>
          ))}
        </div>

        <PressableButton
          disabled={!digits || Number(digits) <= 0 || saving}
          onClick={handleSave}
          className="hig-verdict-ok mt-5 flex h-14 w-full items-center justify-center rounded-hig-control text-[17px] font-extrabold text-hig-ok-ink disabled:opacity-40"
        >
          {saving ? "Saving…" : `Save match ${matchType}${digits || ""}`}
        </PressableButton>
      </div>
    </div>
  );
}
