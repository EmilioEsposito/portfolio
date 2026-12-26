/**
 * When something that scrolls grows, as when the phone keyboard closes, Safari
 * can leave it scrolled past its end: its start is hidden, and nothing is left
 * to scroll to bring it back. This scrolls it back to its end.
 */
export function scrollWithinEnd(element: HTMLElement) {
  const end = element.scrollHeight - element.clientHeight;
  if (element.scrollTop > end) element.scrollTop = end;
}

/**
 * Call when a textarea has changed size, as it does when the phone keyboard
 * opens or closes: its text stays in reach, and the caret in sight.
 */
export function settleTextarea(textarea: HTMLTextAreaElement) {
  scrollWithinEnd(textarea);
  if (document.activeElement === textarea) revealCaret(textarea);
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
  "overflowY",
  "scrollbarGutter",
] as const;

/**
 * Scroll a textarea so its caret shows. Browsers do this as you type, but not
 * when the textarea shrinks under the caret, which is what the iOS keyboard
 * does as it opens.
 */
export function revealCaret(textarea: HTMLTextAreaElement) {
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
