import { comingAddress } from "./coming/choices";
import { taiwanTime, useNow } from "./time";
import { validationAddress } from "./validation/address";
import "./masthead.css";

const PAGES = {
  calls: { name: "Latest calls", address: "/" },
  coming: { name: "Coming calls", address: comingAddress() },
  validation: { name: "Validation", address: validationAddress() },
  ask: { name: "Ask a question", address: "/?page=ask" },
};

export function Masthead({ page }: { page: keyof typeof PAGES }) {
  const now = useNow();
  return (
    <header className="band masthead">
      <div className="masthead-name">Earnings Signals</div>
      <time dateTime={now.toISOString()}>{taiwanTime(now)} in Taiwan</time>
      <nav aria-label="Pages">
        {Object.entries(PAGES).map(([key, { name, address }]) => (
          <a key={key} href={address} aria-current={page === key ? "page" : undefined}>
            {name}
          </a>
        ))}
      </nav>
    </header>
  );
}
