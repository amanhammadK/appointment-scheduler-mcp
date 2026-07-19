import { describe, it, expect } from "vitest";
import { findFreeSlots, listEvents, createEvent } from "../src/tools/calendar.js";

describe("calendar tools", () => {
  it("findFreeSlots throws when timeMin missing", async () => {
    await expect(findFreeSlots("primary", "", "2026-07-20T17:00:00Z", 30)).rejects.toThrow(/timeMin/);
  });

  it("findFreeSlots throws when timeMax missing", async () => {
    await expect(findFreeSlots("primary", "2026-07-20T09:00:00Z", "", 30)).rejects.toThrow(/timeMax/);
  });

  it("listEvents throws without GOOGLE_API_KEY", async () => {
    const tok = process.env.GOOGLE_API_KEY;
    delete process.env.GOOGLE_API_KEY;
    await expect(listEvents()).rejects.toThrow(/GOOGLE_API_KEY/);
    if (tok) process.env.GOOGLE_API_KEY = tok;
  });

  it("createEvent throws without GOOGLE_API_KEY", async () => {
    const tok = process.env.GOOGLE_API_KEY;
    delete process.env.GOOGLE_API_KEY;
    await expect(createEvent("primary", "t", "2026-07-20T10:00:00Z", "2026-07-20T11:00:00Z")).rejects.toThrow(/GOOGLE_API_KEY/);
    if (tok) process.env.GOOGLE_API_KEY = tok;
  });
});
