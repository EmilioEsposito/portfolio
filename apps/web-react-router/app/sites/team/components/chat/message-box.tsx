import {
  useEffect,
  useRef,
  type ComponentProps,
  type ReactNode,
  type RefObject,
} from "react";
import { Textarea } from "~/components/ui/textarea";
import { cn } from "~/lib/utils";
import { scrollWithinEnd, settleTextarea } from "~/sites/team/lib/keep-in-view";

/**
 * Where a chat message is typed. The box grows with the message up to a share
 * of the chat on screen, then the message scrolls inside it. The share is of
 * --chat-vh (useVisualViewportHeight), because the iOS keyboard halves what is
 * on screen without changing dvh: a box sized by dvh ends up under the
 * keyboard, with the end of the message, the caret and Send out of reach.
 * In a row with less room than that, the box takes the room there is.
 */
export function MessageBox({
  ref,
  value,
  ...props
}: Omit<ComponentProps<"textarea">, "ref" | "value"> & {
  ref: RefObject<HTMLTextAreaElement | null>;
  value: string;
}) {
  useEffect(() => {
    const box = ref.current;
    const space = box?.parentElement;
    if (!box || !space) return;
    // Collapse the box to measure the message. The space around it keeps its
    // height meanwhile: otherwise the conversation above would stretch into
    // it, and in Safari stay scrolled away from its last message.
    space.style.minHeight = `${space.offsetHeight}px`;
    box.style.height = "auto";
    const border = box.offsetHeight - box.clientHeight;
    box.style.height = `${box.scrollHeight + border}px`;
    space.style.minHeight = "";
  }, [ref, value]);

  useOnResize(ref, settleTextarea);

  return (
    <div className="flex min-w-0 flex-1 flex-col self-stretch">
      <Textarea
        ref={ref}
        autoComplete="off"
        rows={1}
        value={value}
        // The gutter keeps a desktop scrollbar from rewrapping the message,
        // which would change the height measured above.
        className="min-h-0 max-h-[calc(var(--chat-vh,100dvh)*0.5)] md:max-h-[calc(var(--chat-vh,100dvh)*0.75)] overflow-y-auto overscroll-contain [scrollbar-gutter:stable] resize-none rounded-lg py-2 text-base md:text-sm bg-muted"
        {...props}
      />
    </div>
  );
}

/**
 * What sits above the message box: suggestions, notes, attached files. When
 * the phone keyboard leaves too little room for everything, this gives way
 * first and scrolls, so that the box and Send stay on screen.
 */
export function AboveMessageBox({
  className,
  children,
}: {
  className: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useOnResize(ref, scrollWithinEnd);

  return (
    <div
      ref={ref}
      className={cn(
        // The padding leaves room for focus rings, which scrolling would clip.
        "-m-1 flex min-h-0 shrink-[1000] flex-col overflow-y-auto p-1 empty:hidden",
        className,
      )}
    >
      {children}
    </div>
  );
}

/** Calls `settle` when the element has changed size. */
function useOnResize<T extends HTMLElement>(
  ref: RefObject<T | null>,
  settle: (element: T) => void,
) {
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const observer = new ResizeObserver(() => settle(element));
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref, settle]);
}
