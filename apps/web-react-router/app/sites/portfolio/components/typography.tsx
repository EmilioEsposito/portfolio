import { cn } from "~/lib/utils";

export function P({ className, children }: React.HTMLAttributes<HTMLParagraphElement>) {
  return (
    <p
      className={cn(
        "leading-7 mb-2",
        className
      )}
    >
      {children}
    </p>
  );
}
