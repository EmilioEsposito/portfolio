export const kinds = { instruction: "Instruction", playbook: "Playbook", reference: "Reference" };
export type Kind = keyof typeof kinds;

export interface DocumentFields {
  slug: string;
  title: string;
  description: string;
  kind: Kind;
  visibility: "team" | "private";
}

export interface Summary extends DocumentFields {
  id: string;
  actor: string;
  origin: "agent" | "editor" | "import";
  created_at: string;
  published_at: string | null;
  reviewed_by: string | null;
}

export interface Revision extends Summary {
  content: string;
  history: Summary[];
  base_revision_id: string | null;
  current_id: string | null;
  diff: string;
}

export interface Library {
  can_edit: boolean;
  documents: Summary[];
  drafts: Summary[];
}

export interface Observation {
  id: string;
  subject: string;
  category: string;
  content: string;
  source_type: "gmail" | "quo" | "team";
  source_id: string;
  actor: string;
  created_at: string;
  supersedes_id: string | null;
}

export type Request = <T>(path: string, body?: unknown) => Promise<T>;

export function documentSlug(title: string, kind: Kind): string {
  const key = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 64).replace(/^-|-$/g, "");
  if (!key) return "";
  if (kind === "playbook") return `.claude/skills/${key}/SKILL.md`;
  return (kind === "instruction" ? "instructions/" : "areas/") + key + ".md";
}

export function formattedDate(date: string) {
  return new Date(date).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// The page renders a playbook without its manifest. Editing and downloading
// always operate on the entire file, including the YAML front matter.
export function previewText(content: string, kind: Kind) {
  return kind === "playbook" ? content.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "") : content;
}

export function downloadDocument(revision: Revision) {
  const url = URL.createObjectURL(new Blob([revision.content], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.download = revision.slug.split("/").pop() || "document.md";
  link.href = url;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
