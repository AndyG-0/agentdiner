// Times as people read them, on the server's clock: a phone's own clock can be off.
let skew = 0; // server minus this device, in ms

export const setServerTime = (iso: string) => {
  skew = new Date(iso).getTime() - Date.now();
};
export const nowMs = () => Date.now() + skew;

export function clock(at: string | number | null | undefined): string {
  if (!at) return "";
  const d = new Date(at);
  const time = d.toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
  if (d.toDateString() === new Date(nowMs()).toDateString()) return time;
  const days = Math.abs(d.getTime() - nowMs()) / 86400000;
  return `${d.toLocaleDateString([], days < 6 ? {weekday: "short"} : {month: "short", day: "numeric"})} ${time}`;
}

export const shortTime = (at: string | null) =>
  at ? new Date(at).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", hour12: false}) : "";

export function span(minutes: number): string {
  if (minutes < 1) return "under 1 min";
  if (minutes < 60) return `${Math.round(minutes)} min`;
  const total = Math.round(minutes), hours = Math.floor(total / 60);
  return hours >= 48 ? `${Math.round(hours / 24)} days` : `${hours} h ${total % 60} min`;
}

/** In minutes. */
export const until = (ms: number) => (ms - nowMs()) / 60000;
export const since = (iso: string) => (nowMs() - new Date(iso).getTime()) / 60000;
