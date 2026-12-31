// What the pages read. Everything polls while the page is visible, and stops while it is hidden.
import {QueryClient, keepPreviousData, useQuery, useQueryClient} from "@tanstack/react-query";
import {setServerTime} from "../lib/time";
import {ApiError, type Schemas, request, statusOf} from "./client";

const POLL = 4000;
const LIVE = 2000;
const KEEP = 600; // activity lines

export type TaskState = "open" | "closed" | "all";
export type Activity = {
  id: string; offset?: number; cut: boolean; items: Schemas["Activity"]["items"];
  missing: boolean; // no log yet, or none any more
};

export const makeClient = () => new QueryClient({
  defaultOptions: {
    queries: {
      networkMode: "always", // a LAN or VPN server can be there without internet
      retry: (count, error) => statusOf(error) === 0 && count < 1,
      retryDelay: 1000,
      refetchInterval: POLL,
    },
    mutations: {networkMode: "always"},
  },
});

export const useStatus = () => useQuery({
  queryKey: ["status"],
  queryFn: async ({signal}) => {
    const status = await request("get", "/status", {}, signal);
    setServerTime(status.now);
    return status;
  },
});

export const useTasks = (state: TaskState, q = "") => useQuery({
  queryKey: ["tasks", state, q],
  queryFn: ({signal}) => request("get", "/tasks", {query: {state, q}}, signal),
  placeholderData: keepPreviousData,
});

export const useTask = (n: number) => useQuery({
  queryKey: ["task", n],
  queryFn: ({signal}) => request("get", "/tasks/{n}", {params: {n}}, signal),
  refetchInterval: ({state}) => (state.data?.chat.state ?? "idle") === "idle" && !state.data?.chat.start ? POLL : LIVE,
});

export const useForms = () => useQuery({
  queryKey: ["forms"],
  queryFn: ({signal}) => request("get", "/forms", {}, signal),
  refetchInterval: false,
  staleTime: Infinity,
});

export const usePrs = () => useQuery({
  queryKey: ["prs"],
  queryFn: ({signal}) => request("get", "/prs", {}, signal),
});

export const usePr = (owner: string, repo: string, n: number) => useQuery({
  queryKey: ["pr", owner, repo, n],
  queryFn: ({signal}) => request("get", "/prs/{owner}/{repo}/{n}", {params: {owner, repo, n}}, signal),
});

export const useMetrics = (days: Schemas["Metrics"]["days"]) => useQuery({
  queryKey: ["metrics", days],
  queryFn: ({signal}) => request("get", "/metrics", {query: {days: days as 7 | 30 | 90 | 365}}, signal),
  refetchInterval: 60_000,
  placeholderData: keepPreviousData,
});

/** What was asked for with "Add to config". Only with local tasks: the requests are kept with them. */
export const useEgressRules = (enabled: boolean) => useQuery({
  queryKey: ["egress-rules"],
  queryFn: ({signal}) => request("get", "/egress/rules", {}, signal),
  enabled,
  refetchInterval: ({state}) => state.data?.requests.some((r) => r.status === "pending" || r.status === "running") ? POLL : 60_000,
});

export const useTokens = () => useQuery({
  queryKey: ["tokens"],
  queryFn: ({signal}) => request("get", "/tokens", {}, signal),
  refetchInterval: false,
});

export const useMcpServers = () => useQuery({
  queryKey: ["mcp-servers"],
  queryFn: ({signal}) => request("get", "/mcp-servers", {}, signal),
  refetchInterval: false,
});

/** Add an answer to the lines that are there already. */
export function merge(old: Activity | undefined, got: Schemas["Activity"]): Activity {
  const more = old && !old.missing && !got.fresh;
  const all = more ? [...old.items, ...got.items] : got.items;
  return {id: got.id, offset: got.offset, missing: false, items: all.slice(-KEEP),
    cut: got.cut || Boolean(more && old.cut) || all.length > KEEP};
}

/** What the agent did in a run. `log` is "date/run"; `live`: it is still going. */
export function useActivity(log: string, live: boolean) {
  const client = useQueryClient();
  const queryKey = ["activity", log];
  return useQuery({
    queryKey,
    queryFn: async ({signal}): Promise<Activity> => {
      const old = client.getQueryData<Activity>(queryKey);
      const [date = "", run = ""] = log.split("/");
      const query = old && !old.missing ? {id: old.id, offset: old.offset} : {};
      try {
        return merge(old, await request("get", "/runs/{date}/{run}/activity", {params: {date, run}, query}, signal));
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return {id: "", cut: false, items: [], missing: true};
        throw error;
      }
    },
    refetchInterval: live ? LIVE : false,
  });
}
