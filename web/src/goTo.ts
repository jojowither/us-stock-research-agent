/** Scrolls to the section or the article of a heading and moves the focus to the heading. `atOnce`
 * is for a page just opened: a smooth scroll there can end before it has begun. */
export function goTo(headingId: string, { atOnce = false } = {}) {
  const heading = document.getElementById(headingId);
  if (heading === null) return;
  heading.tabIndex = -1;
  heading.focus({ preventScroll: true });
  const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  (heading.closest("article, section") ?? heading).scrollIntoView({
    behavior: atOnce || still ? "auto" : "smooth",
  });
}
