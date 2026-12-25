/** Text for the reader, with what stands in backticks set as a command. */
export function Sentence({ text }: { text: string }) {
  return text.split("`").map((part, index) =>
    // biome-ignore lint/suspicious/noArrayIndexKey: the parts have no other identity.
    index % 2 === 1 ? <code key={index}>{part}</code> : part,
  );
}
