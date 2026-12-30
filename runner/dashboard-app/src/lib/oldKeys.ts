const OLD = "claude-queue-";
const NEW = "agent-queue-";

/** Take over the sign-in and the unsent texts that this browser kept under the app's earlier name. */
export function adoptOldKeys() {
  try {
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(OLD)) continue;
      const now = NEW + key.slice(OLD.length);
      if (localStorage.getItem(now) === null) localStorage.setItem(now, localStorage.getItem(key) ?? "");
      localStorage.removeItem(key);
    }
  } catch {
    // storage is full or blocked: sign in again
  }
}
