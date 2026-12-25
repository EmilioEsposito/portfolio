import { useId } from "react";
import { Bot, Globe, ShieldAlert, Terminal, TriangleAlert, UserRound } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { cn } from "~/lib/utils";

/** Who acts in a step. The page uses the same icons and colors in its text. */
export type Actor = "script" | "agent" | "person";

const actors: Record<Actor, { name: string; icon: LucideIcon; color: string }> = {
  script: { name: "Script, no AI", icon: Terminal, color: "text-teal-700 dark:text-teal-400" },
  agent: { name: "AI agent", icon: Bot, color: "text-violet-700 dark:text-violet-400" },
  person: { name: "Me", icon: UserRound, color: "text-amber-700 dark:text-amber-400" },
};

export function ActorIcon({ actor }: { actor: Actor }) {
  const { icon: Icon, color } = actors[actor];
  return <Icon aria-hidden="true" className={`size-4 shrink-0 ${color}`} />;
}

interface Step {
  title: string;
  text: string;
  actor?: Actor;
  icon?: LucideIcon;
}

const steps = {
  alert: { title: "Security alert", text: "Dependabot finds a known flaw in a package", icon: ShieldAlert },
  error: { title: "Error in production", text: "Logfire records a failure", icon: TriangleAlert },
  sorting: { title: "Sorting", text: "Every day, by fixed rules", actor: "script" },
  update: { title: "Version update", text: "Compared with npm or PyPI", actor: "script" },
  tests: { title: "Tests", text: "The whole suite", actor: "script" },
  worker: { title: "Worker", text: "Changes the code and opens a pull request", actor: "agent" },
  checks: { title: "Checks and tests", text: "File and package rules, then the whole suite", actor: "script" },
  reviewer: { title: "Reviewer", text: "Reads the change and comments on lines", actor: "agent" },
  me: { title: "I decide", text: "Merge it or close it", actor: "person" },
  production: { title: "Production", text: "Every merge is deployed", icon: Globe },
} satisfies Record<string, Step>;
type StepId = keyof typeof steps;

type Point = [x: number, y: number];
type Box = [x: number, y: number, width: number, height: number];
type LineId =
  | "alert-sorting" | "error-sorting" | "sorting-update" | "sorting-worker" | "sorting-me"
  | "update-tests" | "tests-production" | "tests-worker"
  | "worker-checks" | "checks-reviewer" | "reviewer-me" | "me-production"
  // A problem in the checks or the review joins one line, which ends at the worker and at me.
  | "checks-problem" | "reviewer-problem" | "problem";
type LabelId =
  | "routine" | "major" | "rest" | "tests-pass" | "tests-fail" | "checks-pass" | "checks-fail"
  | "changes" | "back" | "then" | "approves" | "merge";
interface Label {
  text: string[];
  at: Point;
  anchor?: "start" | "middle" | "end";
  /** The label lies on the dark lane, which is dark in both themes. */
  onDark?: boolean;
}
interface Lane {
  box: Box;
  title: Point;
  text: Point;
}

/** One way to lay out the picture. Both draw the same steps, lines and labels. */
interface Layout {
  size: [width: number, height: number];
  type: { title: string; text: string; label: number };
  steps: Record<StepId, Box>;
  lanes: Record<"dark" | "light", Lane>;
  lines: Record<LineId, Point[]>;
  labels: Record<LabelId, Label>;
}

const wide: Layout = {
  size: [1000, 398],
  type: { title: "text-[14px]", text: "text-[12.5px]", label: 13 },
  steps: {
    alert: [2, 2, 156, 82],
    error: [22, 240, 136, 84],
    sorting: [2, 124, 156, 72],
    update: [262, 34, 150, 74],
    tests: [440, 34, 160, 74],
    production: [850, 34, 148, 74],
    worker: [262, 204, 150, 84],
    checks: [440, 204, 160, 84],
    reviewer: [644, 204, 142, 84],
    me: [850, 204, 136, 84],
  },
  lanes: {
    dark: { box: [250, 2, 362, 118], title: [262, 23], text: [297, 23] },
    light: { box: [250, 172, 748, 182], title: [294, 193], text: [332, 193] },
  },
  lines: {
    "alert-sorting": [[80, 84], [80, 124]],
    "error-sorting": [[90, 240], [90, 196]],
    "sorting-update": [[158, 150], [176, 150], [176, 71], [262, 71]],
    "sorting-worker": [[158, 174], [176, 174], [176, 246], [262, 246]],
    "sorting-me": [[10, 196], [10, 388], [952, 388], [952, 288]],
    "update-tests": [[412, 71], [440, 71]],
    "tests-production": [[600, 71], [850, 71]],
    "tests-worker": [[520, 108], [520, 146], [278, 146], [278, 204]],
    "worker-checks": [[412, 246], [440, 246]],
    "checks-reviewer": [[600, 246], [644, 246]],
    "reviewer-me": [[786, 246], [850, 246]],
    "me-production": [[918, 204], [918, 108]],
    "checks-problem": [[520, 288], [520, 326]],
    "reviewer-problem": [[715, 288], [715, 326]],
    problem: [[337, 288], [337, 326], [892, 326], [892, 288]],
  },
  labels: {
    routine: { text: ["routine"], at: [213, 63], anchor: "middle" },
    major: { text: ["new major", "version,", "or an error"], at: [213, 208], anchor: "middle" },
    rest: { text: ["everything else"], at: [22, 380] },
    "tests-pass": { text: ["pass"], at: [731, 63], anchor: "middle" },
    "tests-fail": { text: ["fail"], at: [400, 139], anchor: "middle" },
    "checks-pass": { text: ["pass"], at: [620, 238], anchor: "middle" },
    "checks-fail": { text: ["fail"], at: [528, 311] },
    changes: { text: ["asks for changes"], at: [723, 311] },
    back: { text: ["back to the worker, twice at most"], at: [429, 344], anchor: "middle" },
    then: { text: ["then to me"], at: [804, 344], anchor: "middle" },
    approves: { text: ["approves"], at: [816, 238], anchor: "middle" },
    merge: { text: ["merge"], at: [910, 146], anchor: "end" },
  },
};

const narrow: Layout = {
  size: [336, 680],
  type: { title: "text-[13px]", text: "text-[11px]", label: 11 },
  steps: {
    alert: [2, 2, 162, 58],
    error: [172, 2, 162, 58],
    sorting: [2, 78, 332, 42],
    update: [8, 200, 98, 84],
    tests: [8, 310, 98, 64],
    worker: [134, 200, 116, 82],
    checks: [134, 304, 116, 94],
    reviewer: [134, 424, 116, 80],
    me: [134, 532, 116, 52],
    production: [2, 630, 332, 48],
  },
  lanes: {
    dark: { box: [2, 156, 110, 232], title: [10, 174], text: [10, 189] },
    light: { box: [126, 156, 190, 442], title: [134, 174], text: [134, 189] },
  },
  lines: {
    "alert-sorting": [[83, 60], [83, 78]],
    "error-sorting": [[253, 60], [253, 78]],
    "sorting-update": [[97, 120], [97, 200]],
    "sorting-worker": [[242, 120], [242, 200]],
    "sorting-me": [[327, 120], [327, 570], [250, 570]],
    "update-tests": [[57, 284], [57, 310]],
    "tests-production": [[57, 374], [57, 630]],
    "tests-worker": [[106, 342], [119, 342], [119, 241], [134, 241]],
    "worker-checks": [[192, 282], [192, 304]],
    "checks-reviewer": [[192, 398], [192, 424]],
    "reviewer-me": [[192, 504], [192, 532]],
    "me-production": [[192, 584], [192, 630]],
    "checks-problem": [[250, 351], [305, 351]],
    "reviewer-problem": [[250, 464], [305, 464]],
    problem: [[250, 241], [305, 241], [305, 549], [250, 549]],
  },
  labels: {
    routine: { text: ["routine"], at: [90, 141], anchor: "end" },
    major: { text: ["new major version,", "or an error"], at: [235, 135], anchor: "end" },
    rest: { text: ["the rest"], at: [320, 141], anchor: "end" },
    "tests-pass": { text: ["pass"], at: [63, 408] },
    "tests-fail": { text: ["fail"], at: [104, 302], anchor: "end", onDark: true },
    "checks-pass": { text: ["pass"], at: [198, 415] },
    "checks-fail": { text: ["fail"], at: [255, 346] },
    changes: { text: ["asks for", "changes"], at: [255, 446] },
    back: { text: ["twice", "at most"], at: [255, 223] },
    then: { text: ["then", "to me"], at: [255, 531] },
    approves: { text: ["approves"], at: [198, 522] },
    merge: { text: ["merge"], at: [198, 618] },
  },
};

/** An SVG path through the points, with rounded corners. */
function path(points: Point[]): string {
  const radius = 8;
  return points
    .map(([x, y], i) => {
      const before = points[i - 1];
      const after = points[i + 1];
      if (!before) return `M${x} ${y}`;
      if (!after) return `L${x} ${y}`;
      const start = [x - Math.sign(x - before[0]) * radius, y - Math.sign(y - before[1]) * radius];
      const end = [x + Math.sign(after[0] - x) * radius, y + Math.sign(after[1] - y) * radius];
      return `L${start.join(" ")}Q${x} ${y} ${end.join(" ")}`;
    })
    .join("");
}

function Drawing({ layout, className }: { layout: Layout; className: string }) {
  const arrow = `${useId().replaceAll(":", "")}-arrow`;
  const { type, lanes } = layout;
  const end = `url(#${arrow})`;
  return (
    <svg viewBox={`0 0 ${layout.size.join(" ")}`} aria-hidden="true" className={className}>
      <defs>
        <marker id={arrow} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M1 1L9 5L1 9" fill="none" className="stroke-slate-500 dark:stroke-slate-400" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </marker>
      </defs>

      <LaneBox box={lanes.dark.box} className="fill-slate-800 stroke-slate-800 dark:fill-black dark:stroke-slate-700" />
      <LaneBox box={lanes.light.box} className="fill-amber-50 stroke-amber-200 dark:fill-amber-950/40 dark:stroke-amber-900" />
      <g fontSize={type.label}>
        <text x={lanes.dark.title[0]} y={lanes.dark.title[1]} className="fill-white font-semibold">Dark</text>
        <text x={lanes.dark.text[0]} y={lanes.dark.text[1]} className="fill-slate-300">nobody reads it</text>
        <text x={lanes.light.title[0]} y={lanes.light.title[1]} className="fill-amber-950 font-semibold dark:fill-amber-100">Light</text>
        <text x={lanes.light.text[0]} y={lanes.light.text[1]} className="fill-amber-900 dark:fill-amber-200">I read every change</text>
      </g>

      <g fill="none" strokeWidth="1.6">
        {(Object.keys(layout.lines) as LineId[]).map((id) => (
          <path
            key={id}
            d={path(layout.lines[id])}
            className={id === "update-tests" ? "stroke-slate-400" : "stroke-slate-500 dark:stroke-slate-400"}
            strokeDasharray={id.includes("problem") ? "4 3" : undefined}
            markerStart={id === "problem" ? end : undefined}
            markerEnd={id.endsWith("-problem") ? undefined : end}
          />
        ))}
      </g>

      <g fontSize={type.label}>
        {Object.entries(layout.labels).map(([id, { text, at: [x, y], anchor, onDark }]) => (
          <text key={id} x={x} y={y} textAnchor={anchor} className={onDark ? "fill-white" : "fill-foreground"}>
            {text.map((line, i) => (
              <tspan key={line} x={x} dy={i ? "1.15em" : 0}>
                {line}
              </tspan>
            ))}
          </text>
        ))}
      </g>

      {(Object.entries(steps) as [StepId, Step][]).map(([id, step]) => {
        const [x, y, width, height] = layout.steps[id];
        return (
          <foreignObject key={id} x={x} y={y} width={width} height={height}>
            <div className="flex h-full flex-col justify-center rounded-lg border bg-background px-2 text-foreground">
              <p className={cn("flex items-center gap-1.5 font-semibold", type.title, "leading-tight")}>
                {step.actor && <ActorIcon actor={step.actor} />}
                {step.icon && <step.icon aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />}
                {step.title}
              </p>
              <p className={cn("mt-1 text-muted-foreground", type.text, "leading-tight")}>{step.text}</p>
            </div>
          </foreignObject>
        );
      })}
    </svg>
  );
}

function LaneBox({ box: [x, y, width, height], className }: { box: Box; className: string }) {
  return <rect x={x} y={y} width={width} height={height} rx="14" className={className} />;
}

export default function SoftwareFactoryDiagram() {
  return (
    <figure className="@container">
      <ul className="flex flex-wrap gap-x-5 gap-y-1 text-sm">
        {(Object.keys(actors) as Actor[]).map((actor) => (
          <li key={actor} className="flex items-center gap-1.5">
            <ActorIcon actor={actor} />
            {actors[actor].name}
          </li>
        ))}
      </ul>
      <Drawing layout={wide} className="mt-4 hidden w-full @4xl:block" />
      <Drawing layout={narrow} className="mx-auto mt-4 block w-full max-w-md @4xl:hidden" />
      <figcaption className="sr-only">
        Work starts with a security alert or an error in production, and a script sorts both. For a
        routine alert, it updates the version and runs the
        tests. If they pass, the update goes to production and nobody reads it. If they fail, the
        worker gets it. An error, or an alert that needs a new major version, also goes to the worker,
        an AI agent that changes the code and opens a pull request. Checks and tests run on it, and if they pass,
        a second agent reviews it. A failed check or a request for changes goes back to the worker,
        twice at most, and then to me. A change that the reviewer approves comes to me too, and I
        merge it or close it. Every other alert comes straight to me.
      </figcaption>
    </figure>
  );
}
