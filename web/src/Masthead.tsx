import { comingAddress } from "./coming/choices";
import { taiwanTime, useNow } from "./time";
import "./masthead.css";

// The pages that are still in Streamlit, on the same machine under their own port.
const streamlit = (page: string) => `http://${window.location.hostname}:8501/${page}`;

export function Masthead({ page }: { page: "calls" | "coming" }) {
  const now = useNow();
  return (
    <header className="band masthead">
      <div className="masthead-name">Earnings Signals</div>
      <time dateTime={now.toISOString()}>{taiwanTime(now)} in Taiwan</time>
      <nav aria-label="Pages">
        <a href="/" aria-current={page === "calls" ? "page" : undefined}>
          Latest calls
        </a>
        <a href={comingAddress()} aria-current={page === "coming" ? "page" : undefined}>
          Coming calls
        </a>
        <a href={streamlit("")}>Ask a question</a>
        <a href={streamlit("validation")}>Validation</a>
      </nav>
    </header>
  );
}
