/** The API's names in words, the same everywhere on the page. */

import type {
  CallState,
  Group,
  Hold,
  ListedCall,
  PublishedNumbers,
  TranscriptRequests,
} from "./api/api";
import { taiwanDay } from "./time";

export const upperFirst = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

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
  held_transcript: "Held transcript",
  held_for_good: "Held transcript",
  transcript_not_checked: "Transcript not checked yet",
  held_previous_transcript: "Score not shown: the previous call's transcript is held",
  left_out: "Left out",
  older_format: "Older format",
};

/** "it is too short to be the whole call, as it has under 20,000 characters". */
export const holdInWords = ({ what, why }: Pick<Hold, "what" | "why">) => `${what}, as ${why}`;

/** The state in a few words, for a held transcript with what is wrong with it. */
export function stateInWords({ state, hold }: Pick<ListedCall, "state" | "hold">): string {
  return hold && (state === "held_transcript" || state === "held_for_good")
    ? `Held: ${hold.what}`
    : (STATES[state] ?? "State not known");
}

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

/** "it waits" as "It waits.". */
export const asSentence = (words: string) => `${words.charAt(0).toUpperCase()}${words.slice(1)}.`;

const sentences = (...all: string[]) => all.filter(Boolean).join(" ");

/** "+1.20%" for a change in percent. */
export const change = (percent: number) => `${signed.format(percent)}%`;

const times = (n: number) => (n === 1 ? "once" : `${n} times`);

type Compared = Pick<PublishedNumbers, "peers_with_prices" | "peers">;

/** Whether the mean leaves out a peer, since it has no price on one of the days. */
export const lacksPeers = ({ peers_with_prices: used, peers }: Compared) =>
  used != null && peers != null && used < peers;

export const peersInWords = (compared: Compared) =>
  lacksPeers(compared)
    ? `${compared.peers_with_prices} of its ${compared.peers} peers, the others lack a price`
    : "its peers";

export const peersInShort = (compared: Compared) =>
  lacksPeers(compared) ? `${compared.peers_with_prices} of ${compared.peers} peers` : "peers";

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

const heldSentence = (hold: Hold | null) =>
  hold ? `The transcript of ${hold.fiscal_quarter} is held: ${holdInWords(hold)}.` : "";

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
    case "held_transcript":
      return sentences(
        heldSentence(call.hold),
        "`uv run signals-update` asks the source for the right one.",
      );
    case "held_for_good":
      return sentences(
        heldSentence(call.hold),
        "The source kept sending such a one and is not asked again, so this call cannot be read.",
      );
    case "transcript_not_checked":
      return "Its transcript is stored but not checked yet, so it is not used. `uv run signals-update` checks it.";
    case "held_previous_transcript":
      return sentences(
        "This call was read with a held transcript as the previous call, so its score is not shown.",
        heldSentence(call.hold),
        "`uv run signals-update` reads the call again.",
      );
    case "left_out":
      return `It is left out of the usual reading, because it is too old for the validation or its previous call is no longer fetched. \`uv run signals-read ${call.ticker} --quarter ${call.fiscal_quarter}\` reads it if its transcript is stored.`;
    case "older_format":
      return "It was read, but the reading is stored in an older format. `uv run signals-read --redo` reads it again.";
    default:
      return "This page does not know the state the API gives for this call. Reload the page.";
  }
}
