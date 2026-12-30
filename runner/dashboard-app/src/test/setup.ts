import {cleanup} from "@testing-library/react";
import {afterEach, beforeEach, vi} from "vitest";

beforeEach(() => {
  localStorage.clear();
  window.location.hash = "";
  window.scrollTo = () => undefined; // jsdom has none
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: false, media: query, addEventListener: () => undefined, removeEventListener: () => undefined,
  }));
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
Element.prototype.scrollIntoView = () => undefined; // jsdom has none
