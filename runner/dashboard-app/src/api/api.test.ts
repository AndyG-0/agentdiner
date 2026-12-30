import {beforeEach, expect, test} from "vitest";
import {getToken, setToken} from "../lib/session";
import {fail, serve, status} from "../test/server";
import {ApiError, request} from "./client";
import {merge} from "./queries";

beforeEach(() => setToken("secret"));

test("a call has the token, the path and the query", async () => {
  const {asked} = serve({"GET /runs/2026-01-05/a%20b%2Fc/activity": {}});
  await request("get", "/runs/{date}/{run}/activity", {params: {date: "2026-01-05", run: "a b/c"}, query: {offset: 7, id: undefined}});
  expect(asked).toEqual([{method: "GET", path: "/runs/2026-01-05/a%20b%2Fc/activity", query: {offset: "7"}, body: undefined,
    token: "Bearer secret"}]);
});

test("an error has the server's sentence", async () => {
  serve({"GET /status": fail(409, "Not now.")});
  await expect(request("get", "/status", {})).rejects.toMatchObject({status: 409, message: "Not now."});
  expect(getToken()).toBe("secret");
});

test("no answer is status 0", async () => {
  serve({"GET /status": () => "down"});
  const error = await request("get", "/status", {}).catch((e: unknown) => e);
  expect(error).toBeInstanceOf(ApiError);
  expect(error).toMatchObject({status: 0});
});

test("a session that ended signs out, but not one that started meanwhile", async () => {
  serve({"GET /status": fail(401, "Sign in first.")});
  await expect(request("get", "/status", {})).rejects.toMatchObject({status: 401});
  expect(getToken()).toBe("");
  setToken("old");
  const late = request("get", "/status", {});
  setToken("new");
  await expect(late).rejects.toMatchObject({status: 401});
  expect(getToken()).toBe("new");
  serve({"GET /status": status()});
  expect((await request("get", "/status", {})).build).toBe("one");
});

test("activity adds up, starts over when it is fresh, and has a limit", () => {
  const line = (text: string) => ({at: null, kind: "text" as const, text});
  const first = merge(undefined, {id: "a", offset: 5, fresh: false, cut: false, items: [line("1")]});
  const second = merge(first, {id: "a", offset: 9, fresh: false, cut: false, items: [line("2")]});
  expect(second.items.map((i) => i.text)).toEqual(["1", "2"]);
  expect(merge(second, {id: "b", offset: 2, fresh: true, cut: false, items: [line("3")]}).items).toHaveLength(1);
  const long = merge(second, {id: "a", offset: 99, fresh: false, cut: false, items: Array.from({length: 700}, () => line("x"))});
  expect([long.items.length, long.cut]).toEqual([600, true]);
});
