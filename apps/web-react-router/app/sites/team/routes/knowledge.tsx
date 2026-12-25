import { useCallback, useEffect, useState } from "react";
import { useAuth } from "@clerk/react-router";
import { Link, useSearchParams } from "react-router";
import {
  ArrowLeft, BookOpen, Bot, Check, ChevronRight, Download, FileText, LockKeyhole, Pencil,
  Plus, Search,
} from "lucide-react";
import { Button } from "~/components/ui/button";
import { Input } from "~/components/ui/input";
import { Textarea } from "~/components/ui/textarea";
import { cn } from "~/lib/utils";
import { DocumentEditor, DocumentPreview, type Edit } from "~/sites/team/components/knowledge-editor";
import {
  downloadDocument, formattedDate, kinds, type Library, type Observation, type Request, type Revision, type Summary,
} from "~/sites/team/lib/knowledge";
import { teamTitle } from "~/sites/team/lib/team-meta";

export const meta = () => [{ title: teamTitle("Knowledge") }];

function label(item: Summary) {
  return item.origin === "agent" ? "Drafted by Sernia AI" : item.origin === "import" ? "Original import" : item.actor;
}

const selected = "bg-muted text-foreground";
const muted = "text-sm text-muted-foreground";
const tab = "rounded-md px-3 py-2 text-sm font-medium hover:bg-muted/60";
type Section = "Documents" | "Drafts" | "Reports";

function useRead<T>(request: Request, path: string, body: unknown, version: number): {data?: T; error?: string} {
  const input = JSON.stringify(body);
  const key = path + ":" + version + ":" + input;
  const [state, set] = useState<{ key: string; data?: T; error?: string }>();
  useEffect(() => {
    if (!path) return;
    let current = true;
    request<T>(path, input && JSON.parse(input))
      .then((data) => { if (current) set({ key, data }); })
      .catch((e: Error) => { if (current) set({ key, error: e.message }); });
    return () => { current = false; };
  }, [request, path, input, key]);
  return state?.key === key ? state : {};
}

function Changes({ text }: { text: string }) {
  return (
    <pre className="overflow-x-auto rounded-lg border py-2 text-[13px] leading-6 whitespace-pre-wrap [overflow-wrap:anywhere]">
      {text.split("\n").map((line, i) => (
        <span key={i} className={cn("block px-3", line.startsWith("+") && "bg-emerald-500/15",
          line.startsWith("-") && "bg-red-500/15", line.startsWith("@@") && "text-muted-foreground")}>{line || " "}</span>
      ))}
    </pre>
  );
}

function DocumentView({ entry, admin, busy, open, review, edit }: {
  entry: Revision; admin: boolean; busy: boolean; open: (id: string) => void;
  review: (publish: boolean) => void; edit: () => void;
}) {
  const draft = !entry.published_at;
  const stale = draft && entry.base_revision_id !== entry.current_id;
  const old = !draft && entry.id !== entry.current_id;
  const [view, setView] = useState(draft ? "Changes" : "Preview");
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  return (
    <article className="min-w-0 space-y-5 [overflow-wrap:anywhere]">
      <div className="space-y-2">
        <p className="flex flex-wrap items-center gap-2 text-xs font-medium text-muted-foreground">
          <span className="rounded-md bg-muted px-2 py-1">{kinds[entry.kind]}</span>
          {entry.visibility === "private" ? <><LockKeyhole className="size-3.5" />Administrator only</> : "Team and Sernia AI"}
        </p>
        <h2 className="text-xl font-semibold tracking-tight">{entry.title}</h2>
        {entry.description && <p className={muted}>{entry.description}</p>}
        <p className="text-xs leading-5 text-muted-foreground">{entry.slug}<br />
          {draft ? "Proposed" : "Published"} {formattedDate(entry.published_at ?? entry.created_at)} · {label(entry)}
          {entry.reviewed_by && entry.reviewed_by !== entry.actor && <> · Reviewed by {entry.reviewed_by}</>}
        </p>
      </div>
      {draft && (
        <div className="space-y-3 rounded-lg border border-amber-500/30 bg-amber-500/5 p-4 text-sm">
          <h3 className="font-semibold">{stale ? "A newer version is live" : "Review before publishing"}</h3>
          <p>
            {stale ? "Reapply this change to the current version." :
              entry.visibility === "private" ? "This will be visible only to the administrator." :
              entry.kind === "reference" ? "Publishing shares this document with the team and Sernia AI." :
                "After publication, Sernia AI can follow these instructions. Check the full Markdown and access settings."}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            {!stale && <Button size="sm" disabled={busy} onClick={() => review(true)}><Check className="mr-1.5 size-4" />Publish</Button>}
            {stale && entry.current_id && <Button size="sm" onClick={() => open(entry.current_id!)}>Open current version</Button>}
            <Button size="sm" variant={confirmDiscard ? "destructive" : "outline"} disabled={busy}
              onClick={() => confirmDiscard ? review(false) : setConfirmDiscard(true)}>
              {confirmDiscard ? "Confirm discard" : "Discard"}
            </Button>
            {confirmDiscard && <Button size="sm" variant="ghost" onClick={() => setConfirmDiscard(false)}>Cancel</Button>}
          </div>
        </div>
      )}
      {old && <p className="text-sm">Earlier version. <button className="underline" onClick={() => open(entry.current_id!)}>Open current version</button></p>}
      <div className="flex flex-wrap items-center gap-2">
        {admin && !stale && (
          <Button size="sm" variant="outline" disabled={busy} onClick={edit}>
            <Pencil className="mr-1.5 size-3.5" />{old ? "Restore as draft" : "Edit"}
          </Button>
        )}
        {!old && !draft && entry.visibility === "team" && (
          <Button size="sm" variant="outline" asChild>
            <Link to="/team/chat" state={{ knowledgeSlug: entry.slug }}>
              <Bot className="mr-1.5 size-4" />Ask AI
            </Link>
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={() => downloadDocument(entry)}>
          <Download className="mr-1.5 size-3.5" />Download
        </Button>
      </div>
      <div className="-mx-1 flex flex-wrap gap-1 border-b pb-2" role="group" aria-label="Document view">
        {(admin ? ["Preview", "Markdown", "Changes", "History"] : ["Preview", "Markdown"]).map((name) => (
          <button key={name} aria-pressed={view === name} onClick={() => setView(name)}
            className={cn(tab, name === view ? selected : muted)}>{name}</button>
        ))}
      </div>
      {view === "Preview" && <DocumentPreview content={entry.content} kind={entry.kind} />}
      {view === "Markdown" && <pre className="text-sm whitespace-pre-wrap">{entry.content}</pre>}
      {view === "Changes" && <Changes text={entry.diff || "No text changes."} />}
      {view === "History" && (
        entry.history.length === 0 ? <p className={muted}>No published versions yet.</p> :
        <ul className="divide-y">
          {entry.history.map((rev) => (
            <li key={rev.id}>
              <button className={cn("w-full rounded-md p-3 text-left text-sm hover:bg-muted", rev.id === entry.id && selected)}
                onClick={() => open(rev.id)}>
                <span className="font-medium">{formattedDate(rev.published_at!)}{entry.current_id === rev.id && " · Current"}</span>
                <span className={cn("mt-1 block", muted)}>{rev.title} · {label(rev)}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </article>
  );
}

function ReportView({ admin, request, query }: { admin: boolean; request: Request; query: string }) {
  const [offset, page] = useState(0);
  const [prior, setPrior] = useState(false);
  const [version, refresh] = useState(0);
  const [editing, setEditing] = useState("");
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const rows = useRead<{ items: Observation[]; has_more: boolean }>(request, "/observations",
    { query, include_prior: prior, offset }, version);
  async function correct() {
    setError(""); setSaving(true);
    try {
      await request("/observations/" + editing + "/correct", { content: text });
      setEditing(""); refresh((v) => v + 1); page(0);
    } catch (e) { setError((e as Error).message); }
    finally { setSaving(false); }
  }
  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className={muted}>Reports record what a source said. Verify before acting.</p>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={prior} onChange={(e) => { setPrior(e.target.checked); page(0); setEditing(""); }} />
          Include earlier reports
        </label>
      </div>
      {(error || rows.error) && <p role="alert">{error || rows.error}</p>}
      {!rows.data ? (!rows.error && <p className={muted}>Loading reports…</p>) :
        !rows.data.items.length ? <p className={muted}>No reports found.</p> : (
          <ul className="divide-y rounded-lg border">
            {rows.data.items.map((r) => (
              <li key={r.id} className="space-y-2 p-4 text-sm [overflow-wrap:anywhere]">
                <h3 className="font-semibold">{r.subject} <span className="font-normal text-muted-foreground">· {r.category}</span></h3>
                <p className="whitespace-pre-wrap">{r.content}</p>
                <p className="text-xs text-muted-foreground">
                  {r.source_type === "team" ? "Team correction" : r.source_type === "gmail" ? "Gmail" : "Quo"} · {formattedDate(r.created_at)} · {r.actor}
                </p>
                <details>
                  <summary className="cursor-pointer text-xs text-muted-foreground">Source details</summary>
                  <p className="mt-1 text-xs">Source ID · {r.source_id}<br />Report ID · {r.id}{r.supersedes_id && <><br />Replaces · {r.supersedes_id}</>}</p>
                </details>
                {admin && !prior && (editing === r.id ? (
                  <div className="space-y-2">
                    <Textarea aria-label="Correction" value={text} maxLength={4000} onChange={(e) => setText(e.target.value)} />
                    <Button size="sm" disabled={saving || !text.trim()} onClick={correct}>Save correction</Button>
                    <Button size="sm" variant="ghost" disabled={saving} onClick={() => setEditing("")}>Cancel</Button>
                  </div>
                ) : <button className="text-xs underline" onClick={() => { setEditing(r.id); setText(r.content); }}>Correct report</button>)}
              </li>
            ))}
          </ul>
        )}
      <div className="flex gap-2">
        {offset > 0 && <Button variant="outline" size="sm" onClick={() => page(offset - 50)}>Previous</Button>}
        {rows.data?.has_more && <Button variant="outline" size="sm" onClick={() => page(offset + 50)}>Next</Button>}
      </div>
    </section>
  );
}

function LibraryPage({ request }: { request: Request }) {
  const [params, navigate] = useSearchParams();
  const revision = params.get("revision") || null;
  const [lastSection, setSection] = useState<Section>("Documents");
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [version, refresh] = useState(0);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const listing = useRead<Library>(request, "/browse", { query: search }, version);
  const admin = !!listing.data?.can_edit;
  const creating = admin && params.has("new");
  const drafts = listing.data?.drafts ?? [];
  // A review link from a chat should open the draft list, even on a fresh page.
  const section = revision && listing.data
    ? drafts.some((d) => d.id === revision) ? "Drafts" : "Documents"
    : lastSection;
  const entries = section === "Drafts" ?
    drafts.filter((d) => [d.title, d.description, d.slug].join(" ").toLowerCase().includes(search.toLowerCase())) :
    listing.data?.documents ?? [];
  const active = creating || section === "Reports" ? null : revision ?? entries[0]?.id;
  const document = useRead<Revision>(request, active ? "/revisions/" + (/^[A-Za-z0-9_-]{1,32}$/.test(active) ? active : "invalid") : "", undefined, version);
  const entry = document.data;
  const detailed = creating || revision || editing;
  useEffect(() => {
    const timer = setTimeout(() => setSearch(query.trim()), 200);
    return () => clearTimeout(timer);
  }, [query]);

  function open(id?: string, next: Section = section, fresh = false) {
    setEditing(false); setSection(next); setError(""); setNotice("");
    navigate(id ? { revision: id } : fresh ? { new: "1" } : {});
  }

  async function change(path: string, next: Section, message: string, draft?: Edit, discard = false) {
    setError(""); setNotice(""); setBusy(true);
    try {
      const { id } = await request<{ id: string }>(path, draft ?? {});
      refresh((v) => v + 1);
      setQuery(""); setSearch("");
      open(discard ? undefined : id, next);
      setNotice(message);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  const problem = error || listing.error || document.error;
  const editor = creating || editing;
  return (
    <div className="mx-auto w-full max-w-6xl space-y-5 px-4 py-6 sm:px-6 sm:py-8">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Knowledge</h1>
          <p className={cn("mt-1", muted)}>Private documents and reports for the team.</p>
        </div>
        {admin && !editor &&
          <Button size="sm" onClick={() => open(undefined, "Documents", true)}>
            <Plus className="mr-1.5 size-4" />New document
          </Button>}
      </div>
      {!editor && (
        <div className={cn("flex flex-wrap items-center justify-between gap-3", detailed && "hidden lg:flex")}>
          <div role="group" aria-label="Knowledge sections" className="flex gap-1">
            {(["Documents", ...(admin ? ["Drafts"] as const : []), "Reports"] as const).map((name) => (
              <button key={name} disabled={busy} className={cn(tab, name === section ? selected : muted)}
                aria-pressed={name === section} onClick={() => { setQuery(""); setSearch(""); open(undefined, name); }}>
                {name}{name === "Drafts" && drafts.length > 0 ? " · " + drafts.length : ""}
              </button>
            ))}
          </div>
          <label className="relative w-full sm:w-72">
            <Search className="absolute top-3 left-3 size-4 text-muted-foreground" />
            <Input type="search" placeholder={"Search " + section.toLowerCase()} aria-label="Search knowledge"
              maxLength={300} className="pl-9" value={query} onChange={(e) => setQuery(e.target.value)} />
          </label>
        </div>
      )}
      {problem && <p role="alert" className="rounded-lg border border-destructive/60 p-3 text-sm text-destructive">{problem}</p>}
      {notice && <p role="status" className="text-sm">{notice}</p>}
      {section === "Reports" ? <ReportView key={search} request={request} query={search} admin={admin} /> :
        <div className={cn("grid min-w-0 gap-5", !editor && "lg:grid-cols-[minmax(13rem,1fr)_minmax(0,2fr)]")}>
          {!editor &&
            <nav aria-label="Document list" className={cn("min-w-0 lg:max-h-[72vh] lg:overflow-y-auto", detailed && "hidden lg:block")}>
              {!listing.data ? <p className={muted}>Loading…</p> : !entries.length ?
                <p className="rounded-lg border border-dashed p-4 text-sm">No {section.toLowerCase()} found.</p> :
                <ul className="divide-y rounded-lg border">
                  {entries.map((doc) => (
                    <li key={doc.id}>
                      <button disabled={busy} className={cn("flex w-full items-center gap-3 p-3.5 text-left hover:bg-muted/60", active === doc.id && "lg:bg-muted")}
                        aria-current={active === doc.id ? "page" : undefined} onClick={() => open(doc.id)}>
                        {doc.kind === "playbook" ? <BookOpen className="size-4 shrink-0" /> : <FileText className="size-4 shrink-0" />}
                        <span className="min-w-0 flex-1">
                          <span className="block text-sm font-medium [overflow-wrap:anywhere]">{doc.title}</span>
                          <span className="mt-1 block truncate text-xs text-muted-foreground">
                            {kinds[doc.kind]}{doc.visibility === "private" && " · Admin only"}{section === "Drafts" && " · " + label(doc)}
                          </span>
                        </span>
                        <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
                      </button>
                    </li>
                  ))}
                </ul>}
            </nav>}
          <section aria-label="Document" className={cn("min-w-0 space-y-4 self-start rounded-lg border p-4 sm:p-6",
            editor && "mx-auto w-full max-w-3xl", !detailed && "hidden lg:block")}>
            {detailed && !editor && <Button variant="ghost" size="sm" className="lg:hidden" disabled={busy}
              onClick={() => open()}><ArrowLeft className="mr-1 size-4" />Back to {section.toLowerCase()}</Button>}
            {editor && (creating || entry) ?
              <DocumentEditor key={creating ? "new" : entry?.id} initial={creating ? undefined : entry} saving={busy}
                cancel={() => creating ? open() : setEditing(false)}
                save={(body) => change("/drafts", "Drafts", "Draft saved.", body)} /> :
              entry ? <DocumentView key={entry.id + version} entry={entry} admin={admin} busy={busy} open={open}
                edit={() => setEditing(true)}
                review={(publish) => change("/drafts/" + entry.id + (publish ? "/publish" : "/discard"),
                  publish ? "Documents" : "Drafts", publish ? "Document published." : "Draft discarded.", undefined, !publish)} /> :
              !problem && <p className={muted}>{active || !listing.data ? "Loading document…" : "Select a document to read it here."}</p>}
          </section>
        </div>}
    </div>
  );
}

export default function Knowledge() {
  const { getToken, userId } = useAuth();
  const request = useCallback<Request>(async (path, body) => {
    const token = await getToken();
    const response = await fetch("/api/sernia-knowledge" + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
      cache: "no-store",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) {
      const detail = (await response.json().catch(() => ({}))).detail;
      throw Error(typeof detail === "string" ? detail : "Could not load or save this document. Try again.");
    }
    return response.json();
  }, [getToken]);
  return <LibraryPage key={userId} request={request} />;
}
