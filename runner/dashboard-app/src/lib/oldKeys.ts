const OLD = ["agent-queue-", "claude-queue-"]; // the newest first
const NEW = "agentdiner-";

/** Take over the sign-in and the unsent texts that this browser kept under the app's earlier names. */
export function adoptOldKeys() {
  try {
    for (const old of OLD) {
      for (const key of Object.keys(localStorage)) {
        if (!key.startsWith(old)) continue;
        const now = NEW + key.slice(old.length);
        if (localStorage.getItem(now) === null) localStorage.setItem(now, localStorage.getItem(key) ?? "");
        localStorage.removeItem(key);
      }
    }
  } catch {
    // storage is full or blocked: sign in again
  }
}
