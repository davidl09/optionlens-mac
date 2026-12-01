// A market's live session in words (pure): the engine sends the session (analytics/sessions.py); these are the words
// the live indicator uses for it ("Extended hours", "Overnight session"), for the Status and Dashboard "Market" badge.
import type { LiveSession } from "../api/types";

export const SESSION_WORDS: Record<LiveSession, string> = {
  regular: "open", extended: "extended hours", overnight: "overnight session", closed: "closed",
};
