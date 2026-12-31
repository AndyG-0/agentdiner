import {expect, it} from "vitest";
import {getDraft, setDraft} from "./drafts";
import {adoptOldKeys} from "./oldKeys";
import {getToken, setToken} from "./session";

it("keeps the sign-in and the unsent texts from before the rename", () => {
  localStorage.setItem("claude-queue-token", "mine");
  localStorage.setItem("claude-queue-draft:new", JSON.stringify("half a task"));
  localStorage.setItem("someone-else", "x");
  adoptOldKeys();
  expect(getToken()).toBe("mine");
  expect(getDraft("new")).toBe("half a task");
  expect(Object.keys(localStorage).sort()).toEqual(["agentdiner-draft:new", "agentdiner-token", "someone-else"]);
});

it("prefers what the latest of the earlier names kept", () => {
  localStorage.setItem("claude-queue-token", "older");
  localStorage.setItem("agent-queue-token", "newer");
  adoptOldKeys();
  expect(getToken()).toBe("newer");
  expect(Object.keys(localStorage)).toEqual(["agentdiner-token"]);
});

it("doesn't replace anything newer", () => {
  setToken("new");
  setDraft("5", "new");
  localStorage.setItem("claude-queue-token", "old");
  localStorage.setItem("claude-queue-draft:5", JSON.stringify("old"));
  adoptOldKeys();
  expect([getToken(), getDraft("5")]).toEqual(["new", "new"]);
});
