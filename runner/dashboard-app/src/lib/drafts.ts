// Unsent texts, kept on this device until they are sent or the user signs out.
import {useState} from "react";

const PREFIX = "claude-queue-draft:";

export function getDraft<T>(key: string): T | null {
  try {
    return JSON.parse(localStorage.getItem(PREFIX + key) ?? "null") as T | null;
  } catch {
    return null;
  }
}

export function setDraft(key: string, value: unknown) {
  try {
    localStorage.setItem(PREFIX + key, JSON.stringify(value));
  } catch {
    // storage is full or blocked: the text is still on the page
  }
}

export const dropDraft = (key: string) => localStorage.removeItem(PREFIX + key);

export function clearDrafts() {
  for (const key of Object.keys(localStorage)) if (key.startsWith(PREFIX)) localStorage.removeItem(key);
}

/** Like useState, but the value survives a reload. `drop` goes back to the start value. */
export function useDraft<T>(key: string, start: T) {
  const [value, setValue] = useState<T>(() => getDraft<T>(key) ?? start);
  const set = (next: T) => {
    setValue(next);
    setDraft(key, next);
  };
  const drop = () => {
    setValue(start);
    dropDraft(key);
  };
  return [value, set, drop] as const;
}
