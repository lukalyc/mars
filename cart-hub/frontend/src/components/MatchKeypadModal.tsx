import { useState } from "react";
import { Delete, Wrench, X } from "lucide-react";
import { PressableButton } from "./PressableButton";

interface Props {
  title: string;
  initialEventCode: string;
  initialMatchLabel: string;
  showTestRunOption?: boolean;
  onSelectTestRun?: () => Promise<boolean | void>;
  onClose: () => void;
  onSubmit: (matchLabel: string, eventCode: string) => Promise<boolean | void>;
}

type MatchTypeCode = "P" | "Q" | "E" | "F";

function parseInitialMatch(raw: string): { matchType: MatchTypeCode; digits: string } {
  const trimmed = raw.trim();
  const parsed = /^(P|Q|E|F)(\d+)$/i.exec(trimmed);
  if (parsed) {
    const rawType = parsed[1].toUpperCase() as MatchTypeCode;
    const rawNum = Number(parsed[2]);
    if (rawType === "E" && rawNum >= 14 && rawNum <= 16) {
      return { matchType: "F", digits: String(rawNum - 13) };
    }
    if (rawType === "F") {
      return {
        matchType: "F",
        digits: rawNum >= 1 && rawNum <= 3 ? String(rawNum) : "",
      };
    }
    return { matchType: rawType, digits: parsed[2] };
  }
  const fallbackType = /^(P|Q|E|F)/i.exec(trimmed)?.[1]?.toUpperCase() as
    | MatchTypeCode
    | undefined;
  const fallbackDigits = /\d+/.exec(trimmed)?.[0] ?? "";
  if (fallbackType === "F") {
    const num = Number(fallbackDigits);
    return {
      matchType: "F",
      digits: num >= 1 && num <= 3 ? String(num) : "",
    };
  }
  return { matchType: fallbackType ?? "Q", digits: fallbackDigits };
}

export function MatchKeypadModal({
  title,
  initialEventCode,
  initialMatchLabel,
  showTestRunOption = false,
  onSelectTestRun,
  onClose,
  onSubmit,
}: Props) {
  const initial = parseInitialMatch(initialMatchLabel);

  const [matchType, setMatchType] = useState<MatchTypeCode>(initial.matchType);
  const [digits, setDigits] = useState<string>(initial.digits);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSelectType = (code: MatchTypeCode) => {
    setMatchType(code);
    if (code === "F") {
      setDigits((prev) => (prev === "1" || prev === "2" || prev === "3" ? prev : ""));
    }
  };

  const appendDigit = (d: string) => {
    if (matchType === "F") {
      if (d === "1" || d === "2" || d === "3") {
        setDigits(d);
      }
      return;
    }
    setDigits((prev) => (prev.length >= 3 ? prev : prev === "0" ? d : prev + d));
  };

  const canIncrement = !((matchType === "F" && digits === "3") || Number(digits) >= 999);

  const handleNextMatch = () => {
    if (!digits) {
      setDigits("1");
      return;
    }
    const current = Number(digits);
    if (matchType === "F") {
      if (current < 1) setDigits("1");
      else if (current < 3) setDigits(String(current + 1));
      return;
    }
    if (matchType === "E" && current === 13) {
      setMatchType("F");
      setDigits("1");
      return;
    }
    if (current < 999) {
      setDigits(String(current + 1));
    }
  };

  const handleSave = async () => {
    if (!digits || Number(digits) <= 0) return;
    const targetLabel = `${matchType}${Number(digits)}`;
    setSaving(true);
    setError(null);
    try {
      const ok = await onSubmit(targetLabel, initialEventCode);
      if (ok !== false) {
        onClose();
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save match.");
    } finally {
      setSaving(false);
    }
  };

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

  return (
    <div
      className="hig-modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-4 xl:p-6"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="hig-modal-sheet flex max-h-[88vh] w-full max-w-lg flex-col overflow-y-auto rounded-hig-card border border-hig-sep-subtle hig-glass p-4 text-left xl:p-6">
        <div className="mb-3 flex items-center justify-between gap-3 xl:mb-4">
          <div>
            <h2 className="text-[22px] font-bold leading-tight tracking-[-0.02em] text-hig-ink-primary">
              {title}
            </h2>
            <div className="font-mono text-[13px] text-hig-ink-tertiary">
              Event: {initialEventCode}
            </div>
          </div>
          <PressableButton
            onClick={onClose}
            aria-label="Close match picker"
            data-tip="Close without saving."
            className="flex h-12 w-12 items-center justify-center rounded-hig-control bg-hig-surface-raised text-hig-ink-primary hig-hover-surface hig-tip"
          >
            <X className="h-5 w-5" />
          </PressableButton>
        </div>

        <div className="mb-3 grid grid-cols-3 gap-3 xl:mb-4">
          <div className="col-span-2 flex items-center justify-between gap-3 rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-4 py-2 text-left xl:py-3">
            <div>
              <div className="text-[12px] font-semibold uppercase leading-none tracking-wider text-hig-ink-tertiary">
                Match
              </div>
              <div className="mt-0.5 font-mono text-[34px] font-bold leading-none tracking-[-0.03em] text-hig-active hig-tabular xl:mt-0 xl:text-[40px] xl:leading-tight">
                {matchType}
                {digits || "_"}
              </div>
            </div>
            <PressableButton
              onClick={handleNextMatch}
              disabled={!canIncrement}
              aria-label="Next match"
              data-tip="Increment match number."
              className="flex h-12 min-w-[56px] shrink-0 items-center justify-center rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-3.5 font-mono text-[18px] font-bold text-hig-ink-primary hig-hover-surface hig-tip disabled:cursor-not-allowed disabled:opacity-40"
            >
              +1
            </PressableButton>
          </div>
          <label
            title={initialEventCode}
            className="rounded-hig-tile border border-hig-sep-hairline bg-hig-inset px-3.5 py-2 text-left xl:py-3"
          >
            <span className="block text-[12px] font-semibold uppercase tracking-wider text-hig-ink-tertiary">
              Event
            </span>
            <input
              value={initialEventCode}
              readOnly
              tabIndex={-1}
              inputMode="none"
              aria-readonly="true"
              className="pointer-events-none mt-1 w-full cursor-default bg-transparent font-mono text-[18px] font-bold text-hig-ink-secondary outline-none xl:mt-1.5"
            />
          </label>
        </div>

        <div className="mb-3 grid grid-cols-4 gap-2 rounded-hig-well border border-hig-sep-hairline bg-hig-inset p-1 xl:mb-4 xl:p-1.5">
          {(
            [
              ["P", "Practice"],
              ["Q", "Quals"],
              ["E", "Elims"],
              ["F", "Finals"],
            ] as const
          ).map(([code, label]) => (
            <PressableButton
              key={code}
              onClick={() => handleSelectType(code)}
              className={`h-12 whitespace-nowrap rounded-hig-control text-[14px] font-bold sm:text-[15px] ${
                matchType === code
                  ? "bg-hig-brand text-hig-ink-inverse"
                  : "text-hig-ink-secondary hig-hover-row"
              }`}
            >
              {code} {label}
            </PressableButton>
          ))}
        </div>

        <div className="grid grid-cols-3 gap-2 xl:gap-2.5">
          {["1", "2", "3", "4", "5", "6", "7", "8", "9", "CLR", "0", "DEL"].map((key) => {
            const isDigit = key !== "CLR" && key !== "DEL";
            const isDisabled =
              matchType === "F" && isDigit && key !== "1" && key !== "2" && key !== "3";
            return (
              <PressableButton
                key={key}
                disabled={isDisabled}
                onClick={() => {
                  if (key === "CLR") setDigits("");
                  else if (key === "DEL") setDigits((d) => d.slice(0, -1));
                  else appendDigit(key);
                }}
                className="flex h-12 items-center justify-center rounded-hig-control bg-hig-surface-raised font-mono text-[22px] font-bold text-hig-ink-primary hig-hover-surface hig-tabular disabled:cursor-not-allowed disabled:opacity-35 xl:h-14"
              >
                {key === "DEL" ? <Delete className="h-6 w-6" /> : key}
              </PressableButton>
            );
          })}
        </div>

        {error && (
          <div
            role="alert"
            className="mt-3 rounded-hig-control border border-hig-err-border bg-hig-err-surface px-3.5 py-2.5 text-[13px] font-semibold text-hig-err-text xl:mt-4"
          >
            {error}
          </div>
        )}

        <PressableButton
          disabled={!digits || Number(digits) <= 0 || saving}
          onClick={handleSave}
          className="hig-btn-primary mt-3 flex h-12 w-full items-center justify-center rounded-hig-control text-[17px] xl:mt-5 xl:h-14"
        >
          {saving ? "Saving…" : `Save match ${matchType}${digits || ""}`}
        </PressableButton>

        {showTestRunOption && onSelectTestRun && (
          <PressableButton
            disabled={saving}
            onClick={handleTestRun}
            className="mt-2.5 flex h-12 w-full items-center justify-center gap-2 rounded-hig-control border border-hig-sep-subtle bg-hig-surface-raised px-4 text-[14px] font-semibold text-hig-ink-primary hig-hover-surface xl:mt-3"
          >
            <Wrench className="h-4 w-4" />
            <span>Move to Practice / Test Run</span>
          </PressableButton>
        )}
      </div>
    </div>
  );
}
