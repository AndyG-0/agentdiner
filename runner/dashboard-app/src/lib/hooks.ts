import {useQueryClient} from "@tanstack/react-query";
import {useCallback, useEffect, useState, useSyncExternalStore} from "react";
import {statusOf} from "../api/client";

export function useTitle(title: string | undefined) {
  useEffect(() => {
    if (title) document.title = title;
  }, [title]);
}

export function useMedia(query: string): boolean {
  const subscribe = useCallback((changed: () => void) => {
    const media = window.matchMedia(query);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, [query]);
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches);
}
export const useWide = () => useMedia("(min-width: 1080px)"); // a list next to a task; the same width is in style.css

function onVisibility(changed: () => void) {
  document.addEventListener("visibilitychange", changed);
  return () => document.removeEventListener("visibilitychange", changed);
}
export const useVisible = () => useSyncExternalStore(onVisibility, () => !document.hidden);

export type Said = {text: string; bad?: boolean};

/** Send a change and say how it went. `send` gives the answer, or null when it failed. */
export function useSend(start = "") {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>({text: start});
  async function send<T extends object>(ask: () => Promise<T>): Promise<T | null> {
    setBusy(true);
    try {
      const got = await ask();
      setSaid({text: "message" in got ? String(got.message) : ""});
      return got;
    } catch (error) {
      setSaid({bad: true, text: statusOf(error) > 0 && error instanceof Error ? error.message
        : "No answer from the server. Check the connection, then look whether it went through."});
      return null;
    } finally {
      setBusy(false);
      void client.invalidateQueries({predicate: (q) => q.queryKey[0] !== "forms"});
    }
  }
  return {busy, said, setSaid, send};
}
