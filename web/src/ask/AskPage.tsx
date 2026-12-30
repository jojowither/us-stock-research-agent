import { type FormEvent, useEffect, useRef, useState } from "react";
import { type AnswerWithSources, askQuestion, type Problem } from "../api/api";
import { Masthead } from "../Masthead";
import { Sentence } from "../Sentence";
import "./ask.css";

/** The API's own limit (MAX_QUESTION_LENGTH in src/stock_agent/api.py). */
export const MAX_QUESTION_LENGTH = 1000;

const EXAMPLES = [
  { text: "What was Apple's revenue in its latest fiscal year?", lang: "en" },
  { text: "What does NVIDIA say about supply chain risks?", lang: "en" },
  { text: "微軟最近一個財年的營收是多少？", lang: "zh-Hant" },
];

type Outcome =
  | { state: "nothing" | "blank" | "asking" }
  | { state: "failed"; problem: Problem }
  | { state: "answered"; question: string; reply: AnswerWithSources };

/** Asks the agent one question at a time and shows its answer. */
export function AskPage() {
  const [question, setQuestion] = useState("");
  const [outcome, setOutcome] = useState<Outcome>({ state: "nothing" });
  // Not the state: a second click comes before the page is drawn again, and would cost money.
  const isAsking = useRef(false);
  useEffect(() => {
    document.title = "Ask a question – Earnings Signals";
  }, []);

  const send = async (event: FormEvent) => {
    event.preventDefault();
    if (isAsking.current) return;
    if (question.trim() === "") return setOutcome({ state: "blank" });
    isAsking.current = true;
    setOutcome({ state: "asking" });
    const reply = await askQuestion(question);
    isAsking.current = false;
    setOutcome(
      "problem" in reply
        ? { state: "failed", problem: reply.problem }
        : { state: "answered", question, reply: reply.data },
    );
  };

  return (
    <>
      <Masthead page="ask" />
      <main className="ask">
        <div className="band ask-form">
          <h1>Ask a question</h1>
          <p>Answers from SEC filings and prices, with the sources behind every number.</p>
          <p className="ask-elsewhere">
            Earnings calls are not covered here. Their warnings are on the page{" "}
            <a href="/">Latest calls</a>.
          </p>
          <fieldset aria-label="Examples">
            {EXAMPLES.map(({ text, lang }) => (
              <button key={text} type="button" lang={lang} onClick={() => setQuestion(text)}>
                {text}
              </button>
            ))}
          </fieldset>
          <form onSubmit={send}>
            <label htmlFor="question">Question</label>
            <input
              id="question"
              type="text"
              autoComplete="off"
              maxLength={MAX_QUESTION_LENGTH}
              aria-describedby="question-cost question-length"
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
            />
            <button type="submit" aria-disabled={outcome.state === "asking"}>
              Ask
            </button>
            <p id="question-cost">
              Every question sent costs money: an answer takes several calls to the model.
            </p>
            <p id="question-length">
              {question.length} of {MAX_QUESTION_LENGTH.toLocaleString("en")} characters
            </p>
          </form>
        </div>
        {/* There from the start, or a screen reader would not say what comes into it. */}
        <div aria-live="polite">
          <Result outcome={outcome} />
        </div>
      </main>
    </>
  );
}

function Result({ outcome }: { outcome: Outcome }) {
  switch (outcome.state) {
    case "nothing":
      return null;
    case "blank":
      return (
        <p className="band notice" role="alert">
          Type a question first.
        </p>
      );
    case "asking":
      return (
        <p className="band notice">
          Looking up filings and prices. This can take a minute or more; leaving the page loses the
          answer.
        </p>
      );
    case "failed":
      return (
        <p className="band notice" role="alert">
          <Sentence text={outcome.problem.text} />
        </p>
      );
    case "answered": {
      const { question, reply } = outcome;
      return (
        <article className="band ask-answer">
          <h2>{question}</h2>
          {/* A model's words are shown exactly as written, as the command line prints them. */}
          <p className="ask-words">{reply.answer.text}</p>
          {reply.sources.length > 0 && (
            <>
              <h3>Sources</h3>
              <ul>
                {reply.sources.map((source) => (
                  <li key={source}>{source}</li>
                ))}
              </ul>
            </>
          )}
        </article>
      );
    }
  }
}
