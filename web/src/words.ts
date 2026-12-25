/** The API's names in words, the same everywhere on the page. */

import type { CallState, Group, ListedCall, TranscriptRequests } from "./api/api";
import { taiwanDay } from "./time";

export const GROUPS: Record<Group, string> = {
  validation: "Validation group",
  watch: "Watch group",
};

export const STATES: Record<CallState, string> = {
  read: "Read",
  ready_to_read: "Ready to read",
  waiting_for_previous_transcript: "Waits for the previous transcript",
  not_asked_yet: "Transcript not asked for yet",
  waiting_for_transcript: "Waits for its transcript",
  no_transcript_expected: "No transcript expected",
  wrong_transcript: "Waits: the source sent another call",
  source_has_wrong_call: "The source has the wrong call",
  left_out: "Left out",
  older_format: "Older format",
};

/** "guidance_cut" as "Guidance cut", for signals, industries and whatever else has a name. */
export function readable(name: string): string {
  if (name === "evtol") return "eVTOL";
  const words = name.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const signed = new Intl.NumberFormat("en", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
  signDisplay: "exceptZero",
});

const sentences = (...all: string[]) => all.filter(Boolean).join(" ");

/** "+1.20%" for a change in percent. */
export const change = (percent: number) => `${signed.format(percent)}%`;

const times = (n: number) => (n === 1 ? "once" : `${n} times`);

/** "Asked once, on 25 December 2026; the source had none.", for a call without a transcript. Empty
 * when no request is known. */
export function askedInWords(requests: TranscriptRequests): string {
  const { answered, last_answered_at, failed, last_failed_at } = requests;
  const asked = (n: number, last: string) =>
    `Asked ${times(n)}, ${n === 1 ? "on" : "last on"} ${taiwanDay(last)}`;
  if (answered > 0 && last_answered_at) {
    const none = `${asked(answered, last_answered_at)}; the source had none.`;
    return last_failed_at
      ? `${none} A later request, on ${taiwanDay(last_failed_at)}, got no usable answer.`
      : none;
  }
  return failed > 0 && last_failed_at
    ? `${asked(failed, last_failed_at)}, without a usable answer.`
    : "";
}

/** What a call without a readable reading waits for and what to run, for `Sentence`; null for
 * a read one. */
export function nextStep(call: ListedCall): string | null {
  switch (call.state) {
    case "read":
      return null;
    case "ready_to_read":
      return "Its transcript is stored. `uv run signals-update` reads it.";
    case "waiting_for_previous_transcript":
      return "It waits for the transcript or the announcement of the previous fiscal quarter, which shows what is new in this one. `uv run signals-update` looks for it.";
    case "not_asked_yet":
      return "Its transcript has not been asked for yet: the source answers only 25 requests a day. `uv run signals-update` asks for it when its turn comes.";
    case "waiting_for_transcript":
      return sentences(
        "It waits for its transcript.",
        askedInWords(call.transcript_requests),
        "`uv run signals-update` asks for it again and reads the call once it is there.",
      );
    case "no_transcript_expected":
      return sentences(
        "No transcript is expected any more.",
        askedInWords(call.transcript_requests),
        "The source is not asked again after at least two empty answers, the last of them 30 days or more after the announcement.",
      );
    case "wrong_transcript":
      return "The source sent the transcript of another call, not of the earnings call. It is held and never read. `uv run signals-update` asks for the right one.";
    case "source_has_wrong_call":
      return "The source has the wrong call: it keeps sending the transcript of another one, and is not asked again. This call cannot be read.";
    case "left_out":
      return `It is left out of the usual reading, because it is too old for the validation or its previous call is no longer fetched. \`uv run signals-read ${call.ticker} --quarter ${call.fiscal_quarter}\` reads it.`;
    case "older_format":
      return "It was read, but the reading is stored in an older format. `uv run signals-read --redo` reads it again.";
    default:
      return "This page does not know the state the API gives for this call. Reload the page.";
  }
}
