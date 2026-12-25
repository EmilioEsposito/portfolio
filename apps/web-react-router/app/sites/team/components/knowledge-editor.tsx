import { useState, type FormEvent } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Button } from "~/components/ui/button";
import { Input } from "~/components/ui/input";
import { Textarea } from "~/components/ui/textarea";
import { cn } from "~/lib/utils";
import {
  documentSlug, kinds, previewText, type DocumentFields, type Kind, type Revision,
} from "~/sites/team/lib/knowledge";

const select = "block h-10 w-full rounded-md border bg-background px-3 text-sm font-normal";

export function DocumentPreview({ kind, content }: { kind: Kind; content: string }) {
  // Never fetch URLs embedded in a document, especially in AI-generated drafts.
  return (
    <article className="space-y-3 text-[15px] leading-7 [overflow-wrap:anywhere] [&_h1]:mt-5 [&_h1]:text-xl [&_h2]:mt-6 [&_h2]:text-lg [&_h3]:mt-4 [&_:is(h1,h2,h3,h4)]:font-semibold [&_ul]:list-disc [&_ol]:list-decimal [&_:is(ul,ol)]:pl-6 [&_pre]:overflow-auto [&_pre]:rounded-md [&_pre]:bg-muted [&_pre]:p-3 [&_code]:text-sm [&_:is(td,th)]:border [&_:is(td,th)]:p-2 [&_blockquote]:border-l-2 [&_blockquote]:pl-4">
      <ReactMarkdown skipHtml remarkPlugins={[remarkGfm]} components={{
        img: ({ alt }) => <span className="text-muted-foreground">[Image{alt ? " · " + alt : ""}]</span>,
        a: ({ children, href }) => /^https?:\/\//i.test(href ?? "") ?
          <a className="text-blue-600 underline dark:text-blue-400" target="_blank" rel="noreferrer" href={href}>{children}</a> :
          <span>{children}</span>,
        table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
      }}>{previewText(content, kind)}</ReactMarkdown>
    </article>
  );
}

export interface Edit extends DocumentFields {
  content: string;
  base_revision_id: string | null;
  replaces_id?: string;
}

export function DocumentEditor({ initial, save, cancel, saving }: {
  initial?: Revision; save: (body: Edit) => void; cancel: () => void; saving: boolean;
}) {
  const [title, setTitle] = useState(initial?.title ?? "");
  const [kind, setKind] = useState<Kind>(initial?.kind ?? "reference");
  const [path, setPath] = useState(initial?.slug);
  const [description, setDescription] = useState(initial?.description ?? "");
  const [content, setContent] = useState(initial?.content ?? "");
  const [visibility, setVisibility] = useState(initial?.visibility ?? "private");
  const [preview, setPreview] = useState(false);
  const slug = path ?? documentSlug(title, kind);
  const restoring = initial?.published_at && initial.id !== initial.current_id;
  function submit(e: FormEvent) {
    e.preventDefault();
    save({
      slug, title, description, kind, visibility, content,
      base_revision_id: initial?.current_id ?? null,
      replaces_id: initial && !initial.published_at ? initial.id : undefined,
    });
  }
  return (
    <form onSubmit={submit} className="space-y-5">
      <h2 className="text-xl font-semibold">{restoring ? "Restore as a draft" : initial ? "Edit document" : "New document"}</h2>
      <fieldset disabled={saving} className="min-w-0 space-y-4 [&_label]:block [&_label]:space-y-1.5 [&_label]:text-sm [&_label]:font-medium">
        <label>Title
          <Input className="font-normal" value={title} required maxLength={240} placeholder="Document title"
            onChange={(e) => setTitle(e.target.value)} />
        </label>
        <div className="grid gap-4 sm:grid-cols-2">
          <label>Type
            <select value={kind} disabled={!!initial} className={select}
              onChange={(e) => { setKind(e.target.value as Kind); setPath(undefined); }}>
              {(Object.keys(kinds) as Kind[]).map((key) => <option key={key} value={key}>{kinds[key]}</option>)}
            </select>
          </label>
          <label>Access
            <select value={visibility} className={select}
              onChange={(e) => setVisibility(e.target.value as DocumentFields["visibility"])}>
              <option value="private">Administrator only</option><option value="team">Team and Sernia AI</option>
            </select>
          </label>
        </div>
        {visibility === "team" && kind !== "reference" && (
          <p className="text-sm text-amber-800 dark:text-amber-300">This document can instruct Sernia AI after you publish it.</p>
        )}
        <label>Document path
          <Input value={slug} readOnly={!!initial} maxLength={300} onChange={(e) => setPath(e.target.value)}
            className="font-mono text-sm font-normal read-only:bg-muted" required />
        </label>
        <label>Description
          <Input value={description} onChange={(e) => setDescription(e.target.value)}
            placeholder={kind === "playbook" ? "When should Sernia AI open this playbook?" : "A short summary"}
            className="font-normal" maxLength={2048} required={kind === "playbook"} />
        </label>
        <div className="flex items-center justify-between">
          <label htmlFor="knowledge-body">Markdown</label>
          <Button type="button" size="sm" variant="ghost" onClick={() => setPreview(!preview)}>
            {preview ? "Resume editing" : "Preview"}
          </Button>
        </div>
        {preview && <DocumentPreview kind={kind} content={content} />}
        <Textarea id="knowledge-body" className={cn("min-h-72 font-mono text-sm leading-6", preview && "hidden")}
          readOnly={preview} value={content} onChange={(e) => setContent(e.target.value)} maxLength={512000} />
      </fieldset>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={!title.trim() || !content.trim() || saving}>Save draft</Button>
        <Button type="button" variant="outline" disabled={saving} onClick={cancel}>Cancel</Button>
      </div>
      <p className="text-sm text-muted-foreground">Review the exact changes before publishing.</p>
    </form>
  );
}
