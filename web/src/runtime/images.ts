import type { SyntheticEvent } from "react";

// Product photos come from Open Food Facts. When one can't load, swap in a blank image and show the
// striped "no photo" placeholder instead of the browser's broken-image icon.
const BLANK = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==";

export function hideBroken(e: SyntheticEvent<HTMLImageElement>): void {
  const img = e.currentTarget;
  if (img.src === BLANK) return;
  img.src = BLANK;
  img.classList.add("img-missing");
}
