import type { ChangeEvent } from "react";
import { ApiError, modeLabels } from "./api";
import type { Mode } from "./api";

export const identifierPattern = "[A-Za-z0-9][A-Za-z0-9_\\-]*";
export const assetFileTypes = ".wav,.mp3,audio/wav,audio/mpeg";

export function assetWavLabel(name: string, available = false) {
  return available ? `☑ ${name} · WAV available` : `☐ ${name} · No WAV`;
}

export function assetIdFromFilename(fileName: string) {
  return fileName.replace(/\.(wav|mp3)$/i, "").normalize("NFKD").toLowerCase()
    .replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "audio";
}

export function errorMessage(error: unknown) {
  if (error instanceof ApiError) {
    return error.fields[0]?.message ?? error.message;
  }
  return "Something went wrong while contacting Studio.";
}

export function ModeField({ value, onChange }: { value: Mode; onChange: (mode: Mode) => void }) {
  function select(event: ChangeEvent<HTMLSelectElement>) {
    onChange(event.target.value as Mode);
  }

  return (
    <label className="field">
      <span>Production mode</span>
      <select value={value} onChange={select}>
        {Object.entries(modeLabels).map(([mode, label]) => <option key={mode} value={mode}>{label}</option>)}
      </select>
    </label>
  );
}

export function ErrorMessage({ message }: { message?: string }) {
  return message ? <p className="notice notice-error" role="alert">{message}</p> : null;
}
