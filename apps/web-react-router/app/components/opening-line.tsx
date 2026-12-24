import { useNavigation } from "react-router";

import { cn } from "~/lib/utils";

/** A line across the top from the moment a link is clicked until its page opens. `className` gives it a color. */
export function OpeningLine({ className }: { className: string }) {
  if (useNavigation().state === "idle") return null;
  return (
    <div
      role="progressbar"
      aria-label="Opening the page"
      className={cn("opening-line fixed inset-x-0 top-0 z-50 h-[3px] origin-left", className)}
    />
  );
}
