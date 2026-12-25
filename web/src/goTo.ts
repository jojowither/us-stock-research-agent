/** Scrolls to the section of a heading and moves the focus to the heading. */
export function goTo(headingId: string) {
  const heading = document.getElementById(headingId);
  if (heading === null) return;
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  (heading.closest("section") ?? heading).scrollIntoView({ behavior: still ? "auto" : "smooth" });
}
