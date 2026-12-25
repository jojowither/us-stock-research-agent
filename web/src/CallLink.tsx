import type { MouseEvent, ReactNode } from "react";

/** How a part of the page makes a call the lead story. */
export interface StoryLinks {
  /** The page's address with this call as its lead story. */
  address: (ticker: string, quarter: string) => string;
  open: (ticker: string, quarter: string) => void;
}

export interface CallLinkProps {
  ticker: string;
  quarter: string;
  links: StoryLinks;
  /** Whether it is the lead story already. */
  leads?: boolean;
  children: ReactNode;
}

/** A real link to exactly one call, which this page follows without loading again. */
export function CallLink({ ticker, quarter, links, leads = false, children }: CallLinkProps) {
  const follow = (event: MouseEvent) => {
    // The browser opens a tab or a window itself.
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    links.open(ticker, quarter);
  };
  return (
    <a
      href={links.address(ticker, quarter)}
      aria-current={leads ? "true" : undefined}
      onClick={follow}
    >
      {children}
    </a>
  );
}
