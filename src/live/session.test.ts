import { describe, expect, it } from "vitest";
import { SESSION_WORDS } from "./session";

describe("market session words", () => {
  it("say each session as the live indicator does (Status / Dashboard 'Market')", () => {
    expect(SESSION_WORDS).toEqual({ regular: "open", extended: "extended hours", overnight: "overnight session", closed: "closed" });
  });
});
