// Calls to /api/v1, typed from openapi.json (`npm run types`).
import {getToken, setToken} from "../lib/session";
import type {components, paths} from "./schema";

export type Schemas = components["schemas"];

type Method = "get" | "post" | "patch" | "delete";
type PathsWith<M extends Method> = {
  [P in keyof paths]: paths[P] extends Record<M, {responses: unknown}> ? P : never
}[keyof paths];
type Operation<M extends Method, P extends keyof paths> = paths[P] extends Record<M, infer O> ? O : never;

type Options<O> =
  & (O extends {parameters: {path: infer P}} ? {params: P} : unknown)
  & (O extends {parameters: {query?: infer Q}} ? {query?: Q} : unknown)
  & (O extends {requestBody: {content: {"application/json": infer B}}} ? {body: B} : unknown);
type JsonOf<R> = R extends {content: {"application/json": infer T}} ? T : never;
export type Answer<O> = O extends {responses: infer R}
  ? {[K in keyof R]: K extends 200 | 201 ? JsonOf<R[K]> : never}[keyof R] : never;

const TIMEOUT = 20_000; // a phone that slept can leave a request hanging

/** `status` is 0 when no answer came. The message is a sentence for the user. */
export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}
export const statusOf = (error: unknown) => (error instanceof ApiError ? error.status : -1);

type Loose = {params?: Record<string, string | number>; query?: Record<string, unknown>; body?: unknown};

export async function request<M extends Method, P extends PathsWith<M>>(
  method: M, path: P, options: Options<Operation<M, P>>, signal?: AbortSignal,
): Promise<Answer<Operation<M, P>>> {
  const {params, query, body} = options as Loose;
  let url = `/api/v1${path.replace(/\{(\w+)\}/g, (_, name: string) => encodeURIComponent(String(params?.[name])))}`;
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(query ?? {})) if (value !== undefined) search.set(name, String(value));
  if (search.size) url += `?${search}`;

  const token = getToken();
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";

  const stop = new AbortController();
  const abort = () => stop.abort();
  const timer = setTimeout(abort, TIMEOUT);
  signal?.addEventListener("abort", abort);
  try {
    const answer = await fetch(url, {
      method: method.toUpperCase(), headers, signal: stop.signal, body: body === undefined ? null : JSON.stringify(body),
    });
    const data: unknown = await answer.json().catch(() => null);
    if (answer.ok && data !== null) return data as Answer<Operation<M, P>>;
    if (answer.status === 401 && token && token === getToken()) setToken(""); // the session is over
    const said = (data as Partial<Schemas["Error"]> | null)?.error?.message;
    throw new ApiError(answer.ok ? 0 : answer.status, said ?? `Error ${answer.status}`);
  } catch (error) {
    if (error instanceof ApiError || signal?.aborted) throw error;
    throw new ApiError(0, "Can't reach the server.");
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", abort);
  }
}
