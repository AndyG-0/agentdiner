// The sign-in token, in localStorage.
import {useSyncExternalStore} from "react";
import {clearDrafts} from "./drafts";
import {adoptOldKeys} from "./oldKeys";

const KEY = "agent-queue-token";
adoptOldKeys();
const listeners = new Set<() => void>();
const tell = () => listeners.forEach((listener) => listener());

export const getToken = () => localStorage.getItem(KEY) ?? "";

export function setToken(token: string) {
  if (token) localStorage.setItem(KEY, token);
  else localStorage.removeItem(KEY);
  tell();
}

/** The user's own sign-out. Unsent texts go too; an expired session keeps them. */
export function signOut() {
  clearDrafts();
  setToken("");
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener); // another tab signed in or out
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

export const useToken = () => useSyncExternalStore(subscribe, getToken);
