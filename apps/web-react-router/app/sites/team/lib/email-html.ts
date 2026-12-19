import createDOMPurify, { type Config, type WindowLike } from "dompurify";

/**
 * An email's HTML body, made safe to show on an approval card and to edit
 * there. The HTML comes from a model that reads mail from strangers, so
 * showing it must not run anything, restyle the page around it, or fetch
 * anything: an image address can carry private data out to whoever wrote it,
 * and it would do so before anyone has approved the email.
 */

/** What an email is made of: text, structure and tables. No forms, media or scripts. */
const TAGS = [
  "a", "abbr", "address", "b", "big", "blockquote", "br", "caption", "center",
  "cite", "code", "col", "colgroup", "dd", "del", "div", "dl", "dt", "em",
  "font", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "ins", "li",
  "mark", "ol", "p", "pre", "q", "s", "small", "span", "strike", "strong",
  "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr", "u", "ul",
];

/** No class or id (they would pick up the app's own styles), no background image. */
const ATTRIBUTES = [
  "align", "alt", "bgcolor", "border", "cellpadding", "cellspacing", "color",
  "colspan", "dir", "face", "height", "href", "lang", "rowspan", "size", "src",
  "start", "style", "title", "type", "valign", "width",
];

const RULES: Config = {
  ALLOWED_TAGS: TAGS,
  ALLOWED_ATTR: ATTRIBUTES,
  ALLOW_DATA_ATTR: false,
  ALLOW_ARIA_ATTR: false,
};

/** Inline styles an email uses for type, spacing, borders and tables. Nothing that positions or hides. */
const STYLE_PROPERTIES = new Set([
  "background", "background-color", "border", "border-bottom",
  "border-bottom-color", "border-bottom-style", "border-bottom-width",
  "border-collapse", "border-color", "border-left", "border-left-color",
  "border-left-style", "border-left-width", "border-radius", "border-right",
  "border-right-color", "border-right-style", "border-right-width",
  "border-spacing", "border-style", "border-top", "border-top-color",
  "border-top-style", "border-top-width", "border-width", "color", "font",
  "font-family", "font-size", "font-style", "font-variant", "font-weight",
  "height", "letter-spacing", "line-height", "list-style", "list-style-type",
  "margin", "margin-bottom", "margin-left", "margin-right", "margin-top",
  "max-width", "min-width", "padding", "padding-bottom", "padding-left",
  "padding-right", "padding-top", "text-align", "text-decoration",
  "text-decoration-color", "text-decoration-line", "text-decoration-style",
  "text-indent", "text-transform", "vertical-align", "white-space", "width",
  "word-break",
]);

// No backslash, colon, asterisk or at-sign: a value cannot hide a function
// name behind an escape or a comment, or name an address.
const SAFE_STYLE_VALUE = /^[\w\s#%.,+\-!/'"()]*$/;
const STYLE_FUNCTIONS = new Set(["rgb", "rgba", "hsl", "hsla", "calc"]);

function isSafeStyleValue(value: string): boolean {
  if (!SAFE_STYLE_VALUE.test(value)) return false;
  if ((value.match(/"/g)?.length ?? 0) % 2 || (value.match(/'/g)?.length ?? 0) % 2) {
    return false;
  }
  // The only brackets are a colour's or a sum's; url() and image-set() are not.
  for (const [, name] of value.matchAll(/([\w-]*)\s*\(/g)) {
    if (!STYLE_FUNCTIONS.has(name.toLowerCase())) return false;
  }
  return true;
}

/** Keep the declarations of an inline style that only change how text and boxes look. */
export function cleanInlineStyle(style: string): string {
  const kept: string[] = [];
  for (const declaration of style.split(";")) {
    const colon = declaration.indexOf(":");
    if (colon < 0) continue;
    const property = declaration.slice(0, colon).trim().toLowerCase();
    const value = declaration.slice(colon + 1).trim();
    if (value === "" || !STYLE_PROPERTIES.has(property) || !isSafeStyleValue(value)) {
      continue;
    }
    kept.push(`${property}: ${value}`);
  }
  return kept.join("; ");
}

/** Marks the note that stands in for an image; its value is the image's own HTML. */
const HELD_IMAGE = "data-held-image";

const PARAGRAPHS = new Set([
  "blockquote", "dl", "h1", "h2", "h3", "h4", "h5", "h6", "ol", "p", "pre",
  "table", "ul",
]);
const LINES = new Set(["address", "caption", "center", "dd", "div", "dt", "li", "tr"]);

/** The plain-text version of an email's HTML: its words, line by line. */
function textOf(root: ParentNode): string {
  let out = "";
  const newLine = () => {
    if (out !== "" && !out.endsWith("\n")) out += "\n";
  };
  const blankLine = () => {
    newLine();
    if (out !== "" && !out.endsWith("\n\n")) out += "\n";
  };

  const walk = (node: Node, preformatted: boolean) => {
    if (node.nodeType === 3) {
      const text = node.nodeValue ?? "";
      if (preformatted) {
        out += text;
        return;
      }
      const collapsed = text.replace(/\s+/g, " ");
      out += out === "" || /\s$/.test(out) ? collapsed.replace(/^ /, "") : collapsed;
      return;
    }
    if (node.nodeType !== 1) return;
    const element = node as Element;
    const tag = element.tagName.toLowerCase();

    if (tag === "br") {
      out += "\n";
      return;
    }
    if (tag === "hr") {
      blankLine();
      out += "---";
      blankLine();
      return;
    }
    if (tag === "img") {
      const alt = element.getAttribute("alt")?.trim();
      if (alt) out += `[${alt}]`;
      return;
    }

    const nested = (tag === "ul" || tag === "ol") && element.parentElement?.closest("li");
    const paragraph = PARAGRAPHS.has(tag) && !nested;
    const line = LINES.has(tag) || nested;
    if (paragraph) blankLine();
    else if (line) newLine();

    if (tag === "li") {
      const list = element.parentElement;
      if (list?.tagName.toLowerCase() === "ol") {
        const first = Number.parseInt(list.getAttribute("start") ?? "1", 10) || 1;
        const position = Array.from(list.children)
          .filter((child) => child.tagName.toLowerCase() === "li")
          .indexOf(element);
        out += `${first + position}. `;
      } else {
        out += "- ";
      }
    }
    if ((tag === "td" || tag === "th") && element.previousElementSibling) {
      out = out.replace(/ $/, "") + " | ";
    }

    const start = out.length;
    for (const child of Array.from(element.childNodes)) {
      walk(child, preformatted || tag === "pre");
    }

    if (tag === "a") {
      const href = element.getAttribute("href")?.trim() ?? "";
      const shown = out.slice(start).trim();
      const bare = (address: string) =>
        address.replace(/^(https?:\/\/|mailto:)/i, "").replace(/\/$/, "");
      if (/^https?:\/\//i.test(href) && bare(href) !== bare(shown)) {
        out += shown === "" ? href : ` (${href})`;
      }
    }

    if (paragraph) blankLine();
    else if (line) newLine();
  };

  for (const child of Array.from(root.childNodes)) walk(child, false);
  return out
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

export interface EmailHtml {
  /**
   * The HTML to put on the page. Images that would be fetched are replaced by
   * a note naming them, so that looking at an email tells no one it was seen.
   */
  forDisplay(html: string): string;
  /**
   * The email to send after an edit, from the editor's HTML: cleaned again,
   * with held images back in place, and its plain-text version.
   */
  forSending(editorHtml: string): { html: string; text: string };
}

export function createEmailHtml(window: WindowLike & { document: Document }): EmailHtml {
  // Its own sanitizer: other code on the page keeps its settings.
  const purify = createDOMPurify(window);
  const document = window.document;

  // A template's content is inert: nothing in it loads or runs.
  const parse = (html: string) => {
    const template = document.createElement("template");
    template.innerHTML = html;
    return template;
  };

  const clean = (html: string) => {
    const template = parse(purify.sanitize(html, RULES));
    for (const element of Array.from(template.content.querySelectorAll("[style]"))) {
      const style = cleanInlineStyle(element.getAttribute("style") ?? "");
      if (style) element.setAttribute("style", style);
      else element.removeAttribute("style");
    }
    return template;
  };

  return {
    forDisplay(html) {
      const template = clean(html);
      for (const image of Array.from(template.content.querySelectorAll("img"))) {
        const source = image.getAttribute("src")?.trim() ?? "";
        // An image carried in the email itself fetches nothing.
        if (/^data:image\//i.test(source)) continue;
        const note = document.createElement("span");
        note.setAttribute(HELD_IMAGE, image.outerHTML);
        note.setAttribute("contenteditable", "false");
        const alt = image.getAttribute("alt")?.trim();
        note.textContent = ["Image, not loaded here", alt, source]
          .filter(Boolean)
          .join(": ");
        image.replaceWith(note);
      }
      return template.innerHTML;
    },

    forSending(editorHtml) {
      const edited = parse(editorHtml);
      for (const note of Array.from(edited.content.querySelectorAll(`[${HELD_IMAGE}]`))) {
        note.replaceWith(parse(note.getAttribute(HELD_IMAGE) ?? "").content);
      }
      const template = clean(edited.innerHTML);
      return { html: template.innerHTML, text: textOf(template.content) };
    },
  };
}

let inBrowser: EmailHtml | null = null;

/** The page's own copy. Null on the server, which has no document to parse with. */
export function browserEmailHtml(): EmailHtml | null {
  if (typeof window === "undefined") return null;
  inBrowser ??= createEmailHtml(window);
  return inBrowser;
}
