import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { RotateCcw } from "lucide-react";
import { Button } from "~/components/ui/button";
import { cn } from "~/lib/utils";
import { browserEmailHtml } from "~/sites/team/lib/email-html";

/**
 * Where the visible part of the page is: the iOS keyboard shrinks it and can
 * slide it down the page, and a fixed element that ignores this ends up half
 * under the keyboard with blank space above it.
 */
function useVisibleViewport(active: boolean) {
  const [viewport, setViewport] = useState<{ top: number; height: number } | null>(
    null,
  );
  useEffect(() => {
    const vv = typeof window === "undefined" ? undefined : window.visualViewport;
    if (!active || !vv) return;
    const update = () => setViewport({ top: vv.offsetTop, height: vv.height });
    update();
    vv.addEventListener("resize", update);
    vv.addEventListener("scroll", update);
    return () => {
      vv.removeEventListener("resize", update);
      vv.removeEventListener("scroll", update);
    };
  }, [active]);
  return viewport;
}

const MIRRORED_STYLES = [
  "boxSizing",
  "width",
  "paddingTop",
  "paddingRight",
  "paddingBottom",
  "paddingLeft",
  "borderTopWidth",
  "borderRightWidth",
  "borderBottomWidth",
  "borderLeftWidth",
  "fontFamily",
  "fontSize",
  "fontWeight",
  "fontStyle",
  "letterSpacing",
  "lineHeight",
  "textTransform",
  "wordSpacing",
  "textIndent",
  "tabSize",
] as const;

/**
 * Scroll a textarea so its caret shows. Browsers do this as you type, but not
 * when the textarea shrinks under the caret, which is what the iOS keyboard
 * does to this editor as it opens.
 */
function revealCaret(textarea: HTMLTextAreaElement) {
  const style = window.getComputedStyle(textarea);
  const mirror = document.createElement("div");
  for (const name of MIRRORED_STYLES) mirror.style[name] = style[name];
  mirror.style.position = "absolute";
  mirror.style.visibility = "hidden";
  mirror.style.top = "0";
  mirror.style.left = "-9999px";
  mirror.style.whiteSpace = "pre-wrap";
  mirror.style.overflowWrap = "break-word";
  mirror.textContent = textarea.value.slice(0, textarea.selectionEnd);
  const caret = document.createElement("span");
  caret.textContent = "​";
  mirror.appendChild(caret);
  document.body.appendChild(mirror);
  const caretTop = caret.offsetTop;
  const caretBottom = caretTop + caret.offsetHeight;
  mirror.remove();

  const { scrollTop, clientHeight } = textarea;
  if (caretTop < scrollTop || caretBottom > scrollTop + clientHeight) {
    textarea.scrollTop = Math.max(0, caretBottom - clientHeight * 0.6);
  }
}

/**
 * Where the caret is on screen. A caret on an empty line, or after the last
 * block, has no box of its own, so the nearest thing before it stands in.
 */
function caretBox(range: Range, editor: HTMLElement): DOMRect | null {
  const own = range.getClientRects()[0];
  if (own) return own;
  let node: Node | null = range.endContainer;
  if (node instanceof Element) {
    node = node.childNodes[range.endOffset - 1] ?? node.childNodes[range.endOffset] ?? node;
  }
  while (node && node !== editor) {
    if (node instanceof Element) {
      const box = node.getBoundingClientRect();
      if (box.height > 0) return box;
    } else {
      const text = document.createRange();
      text.selectNodeContents(node);
      const box = text.getClientRects()[0];
      if (box) return box;
    }
    node = node.previousSibling ?? node.parentNode;
  }
  return null;
}

/**
 * The same for the email editor, where the caret is the page's selection and
 * the email scrolls inside `scroller`.
 */
function revealSelection(scroller: HTMLElement, editor: HTMLElement) {
  const selection = window.getSelection();
  if (!selection || selection.rangeCount === 0) return;
  const range = selection.getRangeAt(0);
  if (!editor.contains(range.endContainer)) return;
  const caret = caretBox(range, editor);
  if (!caret) return;
  const view = scroller.getBoundingClientRect();
  if (caret.bottom < view.top || caret.bottom > view.bottom) {
    scroller.scrollTop += caret.bottom - view.top - view.height * 0.6;
  }
}

/** An email's HTML body on an approval card, and where its edit goes. */
export interface HtmlMessage {
  /** The HTML as its author drafted it, which "Restore draft" puts back. */
  draft: string;
  /** The HTML as it stands on the card when the editor opens. */
  value: string;
  /** The edited email and its plain-text version, or null when it is the draft again. */
  onSave: (edit: { html: string; text: string } | null) => void;
}

interface SheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Who the message goes to, shown under the title. */
  recipient: string;
  /** Who wrote the draft: "Sernia AI", or "The lead agent" for a Zillow lead's reply. */
  author: string;
}

/**
 * Full-screen editor for the message on an approval card. On a phone it
 * covers exactly the visible screen and keeps Cancel and Done above the
 * keyboard; on a wider screen it is a large dialog. Edits stay in the editor
 * until Done, so Cancel leaves the card as it was.
 *
 * A text message or a plain email is edited as text. An email with an HTML
 * body is edited in place, looking the way its recipient will see it.
 */
export function MessageEditSheet({
  draft,
  value,
  onSave,
  html,
  author = "Sernia AI",
  ...sheet
}: Omit<SheetProps, "author"> & {
  /** The draft's text, which "Restore draft" puts back. */
  draft: string;
  /** The message as it stands on the card when the editor opens. */
  value: string;
  onSave: (value: string) => void;
  /** Set for an email with an HTML body; the text above is then not edited. */
  html?: HtmlMessage;
  author?: string;
}) {
  return html ? (
    <EmailSheet {...sheet} author={author} html={html} />
  ) : (
    <TextSheet {...sheet} author={author} draft={draft} value={value} onSave={onSave} />
  );
}

function TextSheet({
  draft,
  value,
  onSave,
  ...sheet
}: SheetProps & { draft: string; value: string; onSave: (value: string) => void }) {
  const { open, onOpenChange } = sheet;
  const [text, setText] = useState(value);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const viewport = useVisibleViewport(open);

  useEffect(() => {
    if (open) setText(value);
  }, [open, value]);

  // Keep the caret in sight as the keyboard opens or the screen turns.
  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea || document.activeElement !== textarea) return;
    const frame = requestAnimationFrame(() => revealCaret(textarea));
    return () => cancelAnimationFrame(frame);
  }, [viewport?.top, viewport?.height]);

  // An empty message is never sent; the card would quietly fall back to the draft.
  const canSave = text.trim() !== "";
  const save = () => {
    if (!canSave) return;
    onSave(text);
    onOpenChange(false);
  };

  return (
    <SheetFrame
      {...sheet}
      viewport={viewport}
      canSave={canSave}
      onDone={save}
      edited={text !== draft}
      onRestore={() => setText(draft)}
      onFocusEditor={() => {
        const textarea = textareaRef.current;
        if (!textarea) return;
        textarea.focus();
        textarea.setSelectionRange(textarea.value.length, textarea.value.length);
        revealCaret(textarea);
      }}
    >
      <textarea
        ref={textareaRef}
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
            event.preventDefault();
            save();
          }
        }}
        aria-label="Message"
        autoCapitalize="sentences"
        spellCheck
        className="min-h-0 w-full flex-1 resize-none overflow-y-auto overscroll-contain bg-transparent px-4 py-3 text-base leading-relaxed outline-none placeholder:text-muted-foreground"
      />
    </SheetFrame>
  );
}

function EmailSheet({ html, ...sheet }: SheetProps & { html: HtmlMessage }) {
  const { open, onOpenChange } = sheet;
  const editorRef = useRef<HTMLDivElement | null>(null);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const viewport = useVisibleViewport(open);
  const [status, setStatus] = useState({ edited: false, empty: false });

  // The draft and the card's current email, as the page will write them back
  // out, so that "edited" compares like with like.
  const shown = useMemo(() => {
    const email = open ? browserEmailHtml() : null;
    if (!email) return null;
    const asWritten = (source: string) => {
      const template = document.createElement("template");
      template.innerHTML = email.forDisplay(source);
      return template.innerHTML;
    };
    return { draft: asWritten(html.draft), start: asWritten(html.value) };
  }, [open, html.draft, html.value]);
  const shownRef = useRef(shown);
  shownRef.current = shown;

  const readStatus = useCallback(() => {
    const editor = editorRef.current;
    if (!editor) return;
    setStatus({
      edited: editor.innerHTML !== shownRef.current?.draft,
      empty:
        (editor.textContent ?? "").trim() === "" &&
        editor.querySelector("img, [data-held-image]") === null,
    });
  }, []);

  // The editor owns its content from the moment it mounts; React never
  // writes into it again, so typing and the caret are left alone.
  const mountEditor = useCallback(
    (editor: HTMLDivElement | null) => {
      editorRef.current = editor;
      if (!editor) return;
      editor.innerHTML = shownRef.current?.start ?? "";
      readStatus();
    },
    [readStatus],
  );

  // Keep the caret in sight as the keyboard opens or the screen turns.
  useEffect(() => {
    const editor = editorRef.current;
    const scroller = scrollerRef.current;
    if (!editor || !scroller || !editor.contains(document.activeElement)) return;
    const frame = requestAnimationFrame(() => revealSelection(scroller, editor));
    return () => cancelAnimationFrame(frame);
  }, [viewport?.top, viewport?.height]);

  // An empty email is never sent.
  const canSave = !status.empty;
  const save = () => {
    const editor = editorRef.current;
    const email = browserEmailHtml();
    if (!editor || !email || !shown || !canSave) return;
    html.onSave(editor.innerHTML === shown.draft ? null : email.forSending(editor.innerHTML));
    onOpenChange(false);
  };

  return (
    <SheetFrame
      {...sheet}
      viewport={viewport}
      canSave={canSave}
      onDone={save}
      edited={status.edited}
      onRestore={() => {
        const editor = editorRef.current;
        if (!editor || !shown) return;
        editor.innerHTML = shown.draft;
        readStatus();
      }}
      onFocusEditor={() => {
        const editor = editorRef.current;
        const scroller = scrollerRef.current;
        if (!editor || !scroller) return;
        editor.focus({ preventScroll: true });
        const selection = window.getSelection();
        selection?.selectAllChildren(editor);
        selection?.collapseToEnd();
        revealSelection(scroller, editor);
      }}
    >
      {/* White in either theme: the email is shown as its recipient's mail program shows it. */}
      <div
        ref={scrollerRef}
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain bg-white"
      >
        <div
          ref={mountEditor}
          contentEditable
          role="textbox"
          aria-multiline="true"
          aria-label="Message"
          autoCapitalize="sentences"
          spellCheck
          className="email-paper min-h-full px-4 py-3 text-base outline-none"
          onInput={readStatus}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
              event.preventDefault();
              save();
            }
          }}
          onPaste={(event) => {
            // Text only: a pasted page would bring its own markup and images.
            event.preventDefault();
            const text = event.clipboardData.getData("text/plain");
            if (text) document.execCommand("insertText", false, text);
          }}
        />
      </div>
    </SheetFrame>
  );
}

/** The sheet around either editor: Cancel, the title, Done, and the draft line. */
function SheetFrame({
  open,
  onOpenChange,
  recipient,
  author,
  viewport,
  canSave,
  onDone,
  edited,
  onRestore,
  onFocusEditor,
  children,
}: SheetProps & {
  viewport: { top: number; height: number } | null;
  canSave: boolean;
  onDone: () => void;
  /** Whether the editor's content differs from the draft. */
  edited: boolean;
  onRestore: () => void;
  /** Put the caret at the end of the message and bring it into view. */
  onFocusEditor: () => void;
  children: React.ReactNode;
}) {
  const keyboardOpen =
    viewport !== null && window.innerHeight - viewport.height > 120;

  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/60 max-md:hidden" />
        <DialogPrimitive.Content
          aria-describedby={undefined}
          style={
            viewport
              ? ({
                  "--sheet-top": `${viewport.top}px`,
                  "--sheet-h": `${viewport.height}px`,
                } as React.CSSProperties)
              : undefined
          }
          className={cn(
            "sheet-rise fixed z-50 flex flex-col bg-background outline-none",
            // Phone: exactly the visible screen, following the keyboard.
            "max-md:inset-x-0 max-md:top-[var(--sheet-top,0px)] max-md:h-[var(--sheet-h,100dvh)]",
            // Wider screens: a large centered dialog.
            "md:inset-0 md:m-auto md:h-[min(40rem,calc(100dvh-6rem))] md:w-[min(42rem,calc(100vw-4rem))] md:rounded-xl md:border md:shadow-lg",
          )}
          onOpenAutoFocus={(event) => {
            // On a phone the keyboard would cover half the message before
            // anyone has picked a spot; a tap in the text puts the caret there.
            if (window.matchMedia("(pointer: coarse)").matches) return;
            event.preventDefault();
            onFocusEditor();
          }}
          // A stray click beside the dialog must not throw away an edit.
          onInteractOutside={(event) => event.preventDefault()}
        >
          <header className="grid grid-cols-[1fr_auto_1fr] items-center gap-2 border-b px-2 pb-2 pt-[calc(0.5rem+env(safe-area-inset-top))] md:pt-2">
            <DialogPrimitive.Close asChild>
              <Button variant="ghost" className="justify-self-start">
                Cancel
              </Button>
            </DialogPrimitive.Close>
            <div className="min-w-0 text-center">
              <DialogPrimitive.Title className="text-sm font-semibold">
                Edit message
              </DialogPrimitive.Title>
              <p className="truncate text-xs text-muted-foreground">{recipient}</p>
            </div>
            <Button className="justify-self-end" onClick={onDone} disabled={!canSave}>
              Done
            </Button>
          </header>

          {children}

          <footer
            className={cn(
              "border-t px-4 text-xs text-muted-foreground",
              // The home-bar gap matters only while the keyboard is down.
              !keyboardOpen && "pb-[env(safe-area-inset-bottom)]",
            )}
          >
            <div className="flex min-h-11 items-center gap-2">
              {edited ? (
                <>
                  <span className="flex-1">Edited</span>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="-mr-2 shrink-0 gap-1 text-xs"
                    onClick={onRestore}
                  >
                    <RotateCcw className="h-3 w-3" />
                    Restore draft
                  </Button>
                </>
              ) : (
                <span>{author}&rsquo;s draft</span>
              )}
            </div>
          </footer>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
