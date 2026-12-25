import { Component, type ReactNode } from "react";

/** Says so in place of a blank page when an answer is not what this page was built for, which
 * happens when the page in the browser is older or newer than the API. */
export class Outdated extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false };

  static getDerivedStateFromError() {
    return { broken: true };
  }

  render() {
    if (!this.state.broken) return this.props.children;
    return (
      <main>
        <h1 className="unseen">Earnings signals</h1>
        <p className="band notice" role="alert">
          This page cannot show what the API sent. They may be of different versions: reload the
          page, and if that does not help, build the API's image again.
        </p>
      </main>
    );
  }
}
